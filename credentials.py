"""
Passwords and enable secrets for devices.json, kept in the system keychain.

devices.json used to hold every password in plain text. Now each one can
live in the keychain: the macOS Keychain, Windows Credential Manager, or the
Secret Service on Linux (through the ``keyring`` package). In devices.json
the value is then just the word "keychain":

    "edge-router-01": {"host": "10.0.1.1", "username": "svc-netauto",
                       "password": "keychain", "secret": "keychain", ...}

Each is stored under the service "ios-config-parser" and an account such as
"device/edge-router-01/password" or "jumphost/jump-example/password".

A field missing from devices.json is looked up too, and left out if the
keychain has nothing (key-based logins need no password). A plain-text
value still works, but the app warns about it at start-up.

Command line:

    python credentials.py status  [devices.json]   where each credential is kept
    python credentials.py migrate [devices.json]   move plain-text ones to the keychain
    python credentials.py set     device NAME [password|secret]   (prompts)
    python credentials.py delete  device NAME [password|secret]

Values are never printed.
"""
import argparse
import getpass
import json
import os
import sys
import tempfile

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "ios-config-parser"
FIELDS = ("password", "secret")
MARKER = "keychain"
KINDS = {"device": "devices", "jumphost": "jumphosts"}


class CredentialError(Exception):
    """A credential that devices.json says is in the keychain, but cannot be read."""


def account(kind, name, field):
    return f"{kind}/{name}/{field}"


def _get(kind, name, field):
    try:
        return keyring.get_password(SERVICE, account(kind, name, field))
    except KeyringError as e:
        raise CredentialError(f"Could not read {field} for {kind} {name} from the keychain: {e}") from e


def resolve(kind, name, entry):
    """A copy of a devices.json entry with its password and secret filled in.

    "keychain" means the keychain must have it; a missing field is looked up
    and left out if the keychain has nothing; any other value is used as is.
    """
    resolved = dict(entry)
    for field in FIELDS:
        value = entry.get(field)
        if value is not None and value != MARKER:
            continue                                  # plain text, used as before
        stored = _get(kind, name, field)
        if stored is not None:
            resolved[field] = stored
        elif value == MARKER:
            raise CredentialError(
                f"devices.json says the {field} for {kind} {name} is in the keychain, but it "
                f"is not there. Store it with:\n\n    python credentials.py set {kind} {name} {field}")
        else:
            resolved.pop(field, None)
    return resolved


def plaintext_fields(inventory):
    """[(kind, name, field)] for every credential written out in devices.json."""
    found = []
    for kind, section in KINDS.items():
        for name, entry in (inventory.get(section) or {}).items():
            for field in FIELDS:
                value = entry.get(field)
                if isinstance(value, str) and value and value != MARKER:
                    found.append((kind, name, field))
    return found


def plaintext_warning(inventory):
    """A start-up warning when devices.json still holds credentials, or None."""
    count = len(plaintext_fields(inventory))
    if not count:
        return None
    return (f"Warning: devices.json holds {count} password{'s' if count != 1 else ''} in plain "
            f"text. Move them to the keychain with: python credentials.py migrate")


def migrate(path, out=print):
    """Move plain-text credentials from devices.json into the keychain.

    Every value is stored and read back before devices.json is touched; then
    the file is rewritten in one step with "keychain" in their place. If
    anything fails, devices.json is left as it was.
    """
    with open(path) as f:
        inventory = json.load(f)
    moving = plaintext_fields(inventory)
    if not moving:
        out(f"Nothing to move: {path} holds no plain-text credentials.")
        return 0

    for kind, name, field in moving:
        value = inventory[KINDS[kind]][name][field]
        try:
            keyring.set_password(SERVICE, account(kind, name, field), value)
        except KeyringError as e:
            raise CredentialError(f"Could not store {field} for {kind} {name}: {e}. "
                                  f"{path} was not changed.") from e
        if _get(kind, name, field) != value:
            raise CredentialError(f"The keychain did not return the {field} stored for {kind} "
                                  f"{name}. {path} was not changed.")

    for kind, name, field in moving:
        inventory[KINDS[kind]][name][field] = MARKER

    # Write a new file and swap it in, so a crash cannot leave half a file.
    folder = os.path.dirname(os.path.abspath(path))
    mode = os.stat(path).st_mode & 0o777
    fd, temporary = tempfile.mkstemp(dir=folder, prefix=".devices-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(inventory, f, indent=2)
            f.write("\n")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise

    for kind, name, field in moving:
        out(f"  {kind} {name}: {field} -> keychain")
    out(f"Moved {len(moving)} credential{'s' if len(moving) != 1 else ''} to the keychain "
        f"(service '{SERVICE}'). {path} now says \"keychain\" in their place.\n"
        f"Copies of the old file (backups, other machines) still hold the plain-text values: "
        f"delete them, and consider changing the passwords.")
    return len(moving)


def status(path, out=print):
    """Say where each credential in devices.json comes from, without values."""
    with open(path) as f:
        inventory = json.load(f)
    for kind, section in KINDS.items():
        for name, entry in sorted((inventory.get(section) or {}).items()):
            where = []
            for field in FIELDS:
                value = entry.get(field)
                if value == MARKER or value is None:
                    stored = _get(kind, name, field) is not None
                    if value == MARKER:
                        where.append(f"{field}: keychain" + ("" if stored else " (MISSING)"))
                    elif stored:
                        where.append(f"{field}: keychain")
                else:
                    where.append(f"{field}: PLAIN TEXT")
            if entry.get("key_file"):
                where.append("SSH key file")
            out(f"  {kind} {name}: {', '.join(where) or 'no credentials'}")


def main(argv=None):
    cli = argparse.ArgumentParser(description="Keep devices.json passwords in the system keychain.")
    commands = cli.add_subparsers(dest="command", required=True)
    for command in ("status", "migrate"):
        sub = commands.add_parser(command)
        sub.add_argument("devices_json", nargs="?", default="devices.json")
    for command in ("set", "delete"):
        sub = commands.add_parser(command)
        sub.add_argument("kind", choices=sorted(KINDS))
        sub.add_argument("name")
        sub.add_argument("field", nargs="?", default="password", choices=FIELDS)
    args = cli.parse_args(argv)

    try:
        if args.command == "status":
            status(args.devices_json)
        elif args.command == "migrate":
            migrate(args.devices_json)
        elif args.command == "set":
            value = getpass.getpass(f"{args.field} for {args.kind} {args.name}: ")
            if not value:
                print("Nothing entered; nothing stored.")
                return 1
            keyring.set_password(SERVICE, account(args.kind, args.name, args.field), value)
            print(f"Stored. In devices.json, set \"{args.field}\": \"{MARKER}\" for {args.name} "
                  f"(or leave the field out).")
        elif args.command == "delete":
            try:
                keyring.delete_password(SERVICE, account(args.kind, args.name, args.field))
                print("Deleted.")
            except PasswordDeleteError:
                print("The keychain has no such entry.")
                return 1
    except (CredentialError, KeyringError, OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
