import sys

from cryptography.fernet import Fernet


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "keygen":
        print(Fernet.generate_key().decode())
    elif cmd == "run":
        from .daemon import run
        run()
    elif cmd == "ghrun":
        from .ghrun import run
        run()
    elif cmd == "nlutest":
        from datetime import date
        from . import nlu
        r = nlu.interpret("I wasn't in marketing yesterday", ["Marketing"], date.today())
        print("nlu provider:", nlu._provider(), "->", r)
    elif cmd == "seed":
        from .ghrun import seed
        seed(sys.argv[2])
    else:
        print("usage: python -m registro_notify [run|keygen]")


main()
