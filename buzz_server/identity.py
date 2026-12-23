from hashlib import sha256
import json
import re
import secrets
import subprocess

from .errors import Error

# SEC1 private key, named secp256k1 parameters. OpenSSL performs public-key derivation.
PREFIX = bytes.fromhex("302e0201010420")
SUFFIX = bytes.fromhex("a00706052b8104000a")
ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def owner_digest(agent, conditions):
    return sha256(f"nostr:agent-auth:{agent}:{conditions}".encode()).digest()


def verified_owner_cutoff(tag, agent, principal):
    """Return the exclusive cutoff or None for a verified permanent profile grant."""
    if (isinstance(tag, list) and len(tag) == 4 and all(isinstance(item, str) for item in tag)
            and tag[0] == "auth" and tag[1] == principal != agent
            and re.fullmatch("[0-9a-f]{64}", principal) and re.fullmatch("[0-9a-f]{64}", agent)
            and re.fullmatch("[0-9a-f]{128}", tag[3])):
        limit = re.fullmatch(r"kind=0&created_at<([1-9][0-9]{0,9})", tag[2])
        if (tag[2] in ("", "kind=0") or (limit and int(limit[1]) <= 4294967295)) and schnorr_verify(
                bytes.fromhex(principal), owner_digest(agent, tag[2]), bytes.fromhex(tag[3])):
            return int(limit[1]) if limit else None
    raise Error("invalid_attestation", "Invalid owner signature, keys or grant scope. Request a new signature or clear enrollment while stopped.")


def verify_full_grant(tag, agent, principal):
    """Bind adoption to the exact verified tag, including the original signature."""
    verified_owner_cutoff(tag, agent, principal)
    if tag[2] != "":
        raise Error("invalid_attestation", "Adoption requires an unrestricted owner grant.")
    return sha256(json.dumps(tag, separators=(",", ":")).encode("ascii")).hexdigest()


def operator_public_key(value):
    """Normalize the two public-key formats accepted by guided creation."""
    if re.fullmatch(r"[0-9a-f]{64}", value):
        return value
    return decode_key(value, "npub")


def decode_key(value, prefix):
    """Decode a fixed-size Bech32 npub or nsec without reporting the input."""
    alphabet = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
    if (len(value) != 63 or not value.isascii() or value != value.lower() and value != value.upper()
            or not value.lower().startswith(prefix + "1")):
        return None
    try:
        words = [alphabet.index(char) for char in value.lower()[5:]]
    except ValueError:
        return None
    # Bech32 checksum over the expanded HRP and all data/check symbols.
    remainder = 1
    hrp = [ord(char) for char in prefix]
    for word in [char >> 5 for char in hrp] + [0] + [char & 31 for char in hrp] + words:
        top = remainder >> 25
        remainder = ((remainder & 0x1FFFFFF) << 5) ^ word
        for bit, generator in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            if top & (1 << bit):
                remainder ^= generator
    if remainder != 1 or words[-7] & 0x0F:
        return None
    payload = 0
    for word in words[:-6]:
        payload = (payload << 5) | word
    return (payload >> 4).to_bytes(32, "big").hex()


def compressed_public(scalar):
    try:
        if not 0 < scalar < ORDER:
            raise ValueError()
        p = subprocess.run(["/usr/bin/openssl", "ec", "-inform", "DER", "-pubout", "-conv_form", "compressed", "-outform", "DER"],
                           input=PREFIX + scalar.to_bytes(32, "big") + SUFFIX, capture_output=True,
                           timeout=5, env={"PATH": "/usr/bin:/bin"})
        if p.returncode or len(p.stdout) != 56 or p.stdout[-33] not in (2, 3):
            raise ValueError()
        return p.stdout[-33:]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Error("identity_unavailable", "Cannot verify the agent identity. Install OpenSSL with secp256k1 support or restore a valid identity file.")


def public(key):
    try:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
            raise ValueError()
        return compressed_public(int(key, 16))[1:].hex()
    except ValueError:
        raise Error("identity_unavailable", "Cannot verify the agent identity. Install OpenSSL with secp256k1 support or restore a valid identity file.") from None


def tagged_hash(tag, data):
    prefix = sha256(tag).digest()
    return sha256(prefix + prefix + data).digest()


def schnorr_sign(key, message):
    """BIP-340 signing. OpenSSL supplies the secp256k1 point multiplication."""
    secret = int(key, 16)
    point = compressed_public(secret)
    public_x = point[1:]
    if point[0] == 3:
        secret = ORDER - secret
    mask = tagged_hash(b"BIP0340/aux", secrets.token_bytes(32))
    masked_secret = bytes(a ^ b for a, b in zip(secret.to_bytes(32, "big"), mask, strict=True))
    nonce = int.from_bytes(tagged_hash(b"BIP0340/nonce", masked_secret + public_x + message), "big") % ORDER
    nonce_point = compressed_public(nonce)
    nonce_x = nonce_point[1:]
    if nonce_point[0] == 3:
        nonce = ORDER - nonce
    challenge = int.from_bytes(tagged_hash(b"BIP0340/challenge", nonce_x + public_x + message), "big") % ORDER
    return nonce_x + ((nonce + challenge * secret) % ORDER).to_bytes(32, "big")


def generate():
    key = f"{secrets.randbelow(ORDER - 1) + 1:064x}"
    return key, public(key)


# Public inputs only. Signing continues to use OpenSSL for secret scalars.
FIELD = 2**256 - 2**32 - 977
GENERATOR = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
             0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(left, right):
    if left is None or right is None:
        return left or right
    x, y = left
    u, v = right
    if x == u:
        if y != v or not y:
            return None
        slope = 3 * x * x * pow(2 * y, -1, FIELD) % FIELD
    else:
        slope = (v - y) * pow(u - x, -1, FIELD) % FIELD
    result = (slope * slope - x - u) % FIELD
    return result, (slope * (x - result) - y) % FIELD


def schnorr_verify(pubkey, message, signature):
    """Verify a BIP-340 signature over a 32-byte digest."""
    if len(pubkey) != 32 or len(message) != 32 or len(signature) != 64:
        return False
    x = int.from_bytes(pubkey, "big")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    if x >= FIELD or r >= FIELD or s >= ORDER:
        return False
    square = (x**3 + 7) % FIELD
    y = pow(square, (FIELD + 1) // 4, FIELD)
    if y * y % FIELD != square:
        return False
    # Compute R = sG - eP with the odd root for -P.
    negative = (x, y if y & 1 else FIELD - y)
    e = int.from_bytes(tagged_hash(b"BIP0340/challenge", signature[:32] + pubkey + message), "big") % ORDER
    point = None
    for bit in reversed(range(256)):
        point = _add(point, point)
        if s >> bit & 1:
            point = _add(point, GENERATOR)
        if e >> bit & 1:
            point = _add(point, negative)
    return point is not None and point[0] == r and point[1] % 2 == 0
