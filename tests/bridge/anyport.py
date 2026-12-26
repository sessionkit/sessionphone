"""The demo's gate on a port of this machine's choosing, for its tests.

The gate takes one number by TCP and by UDP. The machine chooses it for TCP,
and now and then another program has the same number by UDP: then the next one.
"""
import errno


async def listen(gate):
    """-> the TCP server of GATE, listening."""
    while True:
        try:
            return await gate.listen(port=0)
        except OSError as err:
            if err.errno != errno.EADDRINUSE:
                raise
