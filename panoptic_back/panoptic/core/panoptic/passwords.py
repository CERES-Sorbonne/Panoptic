"""Password hashes: scrypt with a salt, as `scrypt$<salt>$<hash>` in hex."""
import hashlib
import hmac
import secrets

_COST = {'n': 2 ** 14, 'r': 8, 'p': 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f'scrypt${salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_COST).hex()}'


def check_password(password: str, stored: str | None) -> bool:
    if stored is None:
        return False
    try:
        kind, salt, digest = stored.split('$')
        salt, digest = bytes.fromhex(salt), bytes.fromhex(digest)
    except ValueError:
        return False
    return kind == 'scrypt' and hmac.compare_digest(hashlib.scrypt(password.encode(), salt=salt, **_COST), digest)
