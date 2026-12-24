"""Telling people apart safely: the email address an account is known by, and the
network address a request came from.

Both are used to match and to limit. An address that two different mailboxes could
share, or a client address the sender can write, would let one person act as, or be
counted as, another.
"""

from ipaddress import IPv6Address, ip_address

from starlette.requests import HTTPConnection


def normalize_email(email: str) -> str:
    """An address as accounts store it: trimmed, and in lower case.

    A few non-ASCII letters turn into plain ASCII letters in lower case, such as the
    Kelvin sign (U+212A), which becomes "k". Lowering those would make an address that
    is a different mailbox, which a sign-in provider could verify, read the same as
    someone else's account, so they are kept as they are. Every other letter is lowered
    as before, so stored addresses still match.
    """
    return "".join(
        letter.lower() if letter.isascii() or not letter.lower().isascii() else letter
        for letter in email.strip()
    )


GMAIL_DOMAINS: frozenset[str] = frozenset({"gmail.com", "googlemail.com"})


def mailbox(email: str) -> str:
    """The inbox ``email`` most likely reaches, for limiting what one inbox is sent: a
    ``+tag`` is dropped, and Gmail ignores dots. Only for counting: accounts are matched by
    :func:`normalize_email`, since elsewhere such addresses can be different people's."""
    local, _, domain = normalize_email(email).rpartition("@")
    local = local.partition("+")[0] or local
    if domain in GMAIL_DOMAINS:
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def _limited_as(address: str) -> str:
    """``address`` as attempts are counted: an IPv6 address by its /64 network, all of which
    one home or server is given, so moving within it does not start a new count."""
    try:
        parsed = ip_address(address)
    except ValueError:
        return address
    if not isinstance(parsed, IPv6Address):
        return address
    if parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return f"{IPv6Address(int(parsed) >> 64 << 64)}/64"


def client_address(connection: HTTPConnection) -> str:
    """The address the request came from, for limiting attempts per client.

    Behind Cloud Run, the client's own address is the last entry of
    ``X-Forwarded-For``: Google's front end appends it to whatever the client sent, and
    the entries before it are the client's to write. Uvicorn's ``--proxy-headers`` takes
    the first entry instead, so it is not used here. Without the header, as in
    development, the connection's own address is used. An IPv6 address is given as its
    /64 network.
    """
    forwarded = [
        entry.strip()
        for value in connection.headers.getlist("x-forwarded-for")
        for entry in value.split(",")
        if entry.strip()
    ]
    if forwarded:
        return _limited_as(forwarded[-1])
    return _limited_as(connection.client.host) if connection.client else "unknown"
