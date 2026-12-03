#!/usr/bin/env python3
"""Seal/unseal a MuseTalk preview for safe artifact transport.

The MP4 is encrypted with AES-256-CBC and authenticated with HMAC-SHA256.
The random AES, IV, and HMAC keys are wrapped with an RSA-OAEP recipient key.
Only encrypted files should be uploaded to shared or public artifact storage.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

AES_KEY_BYTES = 32
IV_BYTES = 16
HMAC_KEY_BYTES = 32
MATERIAL_BYTES = AES_KEY_BYTES + IV_BYTES + HMAC_KEY_BYTES


def _run(command: list[str], *, capture: bool = False) -> bytes:
    try:
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("OpenSSL is required for preview envelope encryption.") from exc
    if result.returncode != 0:
        raise RuntimeError("OpenSSL failed while processing the encrypted preview.")
    return result.stdout if capture else b""


def _rsa_public_key_size(public_key: Path) -> int:
    text = _run(
        ["openssl", "pkey", "-pubin", "-in", str(public_key), "-text", "-noout"],
        capture=True,
    ).decode("utf-8", errors="replace")
    match = re.search(r"Public-Key:\s*\((\d+) bit\)", text)
    if not match or "Modulus:" not in text:
        raise RuntimeError("Recipient key must be an RSA public key in PEM format.")
    bits = int(match.group(1))
    if bits < 2048:
        raise RuntimeError("Recipient RSA public key must be at least 2048 bits.")
    return bits


def seal(input_path: Path, public_key: Path, output_dir: Path) -> tuple[Path, Path, Path]:
    if not input_path.is_file() or input_path.stat().st_size < 1:
        raise RuntimeError("Preview input is missing or empty.")
    if not public_key.is_file():
        raise RuntimeError("Recipient RSA public key is missing.")
    _rsa_public_key_size(public_key)
    output_dir.mkdir(parents=True, exist_ok=True)

    ciphertext = output_dir / "musetalk_preview.mp4.enc"
    mac_file = output_dir / "musetalk_preview.mp4.hmac"
    wrapped_key = output_dir / "musetalk_preview.key.oaep"
    aes_key = secrets.token_bytes(AES_KEY_BYTES)
    iv = secrets.token_bytes(IV_BYTES)
    mac_key = secrets.token_bytes(HMAC_KEY_BYTES)

    _run([
        "openssl", "enc", "-aes-256-cbc", "-nosalt", "-K", aes_key.hex(), "-iv", iv.hex(),
        "-in", str(input_path), "-out", str(ciphertext),
    ])
    digest = hmac.new(mac_key, ciphertext.read_bytes(), hashlib.sha256).hexdigest()
    mac_file.write_text(digest + "\n", encoding="ascii")

    with tempfile.TemporaryDirectory(prefix="musetalk-key-") as temp_dir:
        material = Path(temp_dir) / "key-material.bin"
        material.write_bytes(aes_key + iv + mac_key)
        _run([
            "openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", str(public_key),
            "-in", str(material), "-out", str(wrapped_key),
            "-pkeyopt", "rsa_padding_mode:oaep",
            "-pkeyopt", "rsa_oaep_md:sha256",
            "-pkeyopt", "rsa_mgf1_md:sha256",
        ])
    return ciphertext, mac_file, wrapped_key


def unseal(
    ciphertext: Path,
    mac_file: Path,
    wrapped_key: Path,
    private_key: Path,
    output_path: Path,
) -> Path:
    for path in (ciphertext, mac_file, wrapped_key, private_key):
        if not path.is_file():
            raise RuntimeError("An encrypted preview component or private key is missing.")
    material = _run([
        "openssl", "pkeyutl", "-decrypt", "-inkey", str(private_key),
        "-in", str(wrapped_key),
        "-pkeyopt", "rsa_padding_mode:oaep",
        "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256",
    ], capture=True)
    if len(material) != MATERIAL_BYTES:
        raise RuntimeError("Wrapped preview key material has an unexpected size.")

    aes_key = material[:AES_KEY_BYTES]
    iv = material[AES_KEY_BYTES:AES_KEY_BYTES + IV_BYTES]
    mac_key = material[AES_KEY_BYTES + IV_BYTES:]
    expected = mac_file.read_text(encoding="ascii").strip()
    actual = hmac.new(mac_key, ciphertext.read_bytes(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, actual):
        raise RuntimeError("Encrypted preview authentication failed; refusing to decrypt.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output_path.with_name(output_path.name + ".part")
    try:
        _run([
            "openssl", "enc", "-d", "-aes-256-cbc", "-nosalt", "-K", aes_key.hex(), "-iv", iv.hex(),
            "-in", str(ciphertext), "-out", str(temporary_output),
        ])
        if temporary_output.stat().st_size < 1:
            raise RuntimeError("Decrypted preview is empty.")
        temporary_output.replace(output_path)
    except Exception:
        temporary_output.unlink(missing_ok=True)
        raise
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    seal_parser = commands.add_parser("seal", help="Encrypt a preview for artifact transport")
    seal_parser.add_argument("--input", type=Path, required=True)
    seal_parser.add_argument("--public-key", type=Path, required=True)
    seal_parser.add_argument("--output-dir", type=Path, required=True)
    open_parser = commands.add_parser("open", help="Decrypt a preview with its private key")
    open_parser.add_argument("--ciphertext", type=Path, required=True)
    open_parser.add_argument("--mac", type=Path, required=True)
    open_parser.add_argument("--wrapped-key", type=Path, required=True)
    open_parser.add_argument("--private-key", type=Path, required=True)
    open_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.operation == "seal":
            ciphertext, mac_file, wrapped_key = seal(args.input, args.public_key, args.output_dir)
            print(f"Encrypted preview ready: {ciphertext.name}, {mac_file.name}, {wrapped_key.name}")
        else:
            output = unseal(args.ciphertext, args.mac, args.wrapped_key, args.private_key, args.output)
            print(f"Preview decrypted locally: {output.name}")
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
