import socket


def resolve_smtp_ipv4(host: str, port: int) -> str:
    try:
        addr_info = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        if addr_info:
            return addr_info[0][4][0]
    except socket.gaierror:
        pass
    return host
