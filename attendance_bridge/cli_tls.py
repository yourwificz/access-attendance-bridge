"""Shared explicit TLS options and redacted CLI diagnostics."""

import sys


def add_tls_arguments(parser):
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument("--ca-file", help="Additional trusted PEM CA file")
    tls.add_argument(
        "--insecure", action="store_true",
        help="Disable TLS certificate and hostname verification (unsafe; HTTPS still required)",
    )


def tls_diagnostics(insecure):
    if not insecure:
        return {}
    print("WARNING: --insecure disables TLS certificate and hostname verification; "
          "the console identity is not verified.", file=sys.stderr)
    return {"tls_verification": "disabled"}
