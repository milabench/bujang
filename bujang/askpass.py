"""The SSH_ASKPASS program of the ssh logins started from the UI (see :mod:`bujang.sshlogin`).

ssh runs it once per prompt (``SSH_ASKPASS_REQUIRE=force``) with the prompt text as its only
argument: an MFA passcode, a password, a host key confirmation, ... It hands the prompt to the
bujang server over the unix socket ``BUJANG_ASKPASS_SOCK``, waits for the answer typed in the UI
and prints it on stdout for ssh. No answer (cancelled, timed out): exit 1, ssh gives up.

Standard library only: it runs as ``python askpass.py <prompt>``, bujang need not be importable.
"""

from __future__ import annotations

import json
import os
import socket
import sys

SOCK_ENV = "BUJANG_ASKPASS_SOCK"
TOKEN_ENV = "BUJANG_ASKPASS_TOKEN"


def main(argv: list[str]) -> int:
    path = os.environ.get(SOCK_ENV)
    if not path:
        print(f"bujang askpass: {SOCK_ENV} is not set", file=sys.stderr)
        return 1
    request = {
        "token": os.environ.get(TOKEN_ENV, ""),
        "prompt": argv[1] if len(argv) > 1 else "",
        # "confirm": a yes / no question, "none": a notice only (no answer expected), "": a prompt
        "kind": os.environ.get("SSH_ASKPASS_PROMPT", ""),
    }
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(path)
            sock.sendall(json.dumps(request).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
    except OSError as exc:
        print(f"bujang askpass: {exc}", file=sys.stderr)
        return 1
    try:
        reply = json.loads(data or b"{}")
    except ValueError:
        return 1
    answer = reply.get("answer")
    if not isinstance(answer, str):
        return 1
    sys.stdout.write(answer + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
