# The worker processes import server.py, so nothing they need may live in this file.
from .server import main

if __name__ == "__main__":
    main()
