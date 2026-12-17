from email.message import Message
from io import BytesIO
import socket

import pytest

from app.services import source_reader


def test_public_redirect_is_revalidated_and_never_connected(monkeypatch):
    opened = []

    def dns(host, port, **kwargs):
        address = {"example.test": "93.184.216.34", "internal.test": "127.0.0.1"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port))]

    class Redirect:
        status = 302

        def getheader(self, name):
            assert name == "Location"
            return "http://internal.test/private"

        def close(self):
            pass

    class Connection:
        def __init__(self, host, port, **kwargs):
            opened.append(host)

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return Redirect()

        def close(self):
            pass

    monkeypatch.setattr(source_reader.socket, "getaddrinfo", dns)
    monkeypatch.setattr(source_reader.http.client, "HTTPSConnection", Connection)
    with pytest.raises(source_reader.SourceReadError, match="only public web addresses"):
        source_reader.read_source("https://example.test")
    assert opened == ["example.test"]


@pytest.mark.parametrize("archive", [False, True])
def test_reader_pins_connection_and_extracts_main_text(monkeypatch, archive):
    connected = []
    response = BytesIO(b"<nav>Skip navigation</nav><main><h1>Market report</h1><p>Market demand rose.</p>"
                       b"<script>Hidden script</script><p>Supply was stable.</p></main>")
    response.status = 200
    response.headers = Message()
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response.getheader = response.headers.get

    class Connection:
        sock = None

        def __init__(self, host, port, **kwargs):
            assert host == "example.test"
            assert port == 443

        def request(self, method, path, **kwargs):
            assert (method, path) == ("GET", "/report")
            self._create_connection(("example.test", 443), 1, None)

        def getresponse(self):
            return response

        def close(self):
            pass

    monkeypatch.setattr(source_reader, "_public_address", lambda *_: "93.184.216.34")
    monkeypatch.setattr(source_reader.socket, "create_connection", lambda target, *_: connected.append(target))
    monkeypatch.setattr(source_reader.http.client, "HTTPSConnection", Connection)
    url = "https://example.test/report"
    if archive:
        capture = source_reader.capture_source(url, archive=True)
        assert capture.passages == ({"locator": "Market report",
                                     "text": "Market demand rose.\n\nSupply was stable."},)
    else:
        assert source_reader.read_source(url) == "Market report\n\nMarket demand rose.\n\nSupply was stable."
    assert connected == [("93.184.216.34", 443)]
    assert response.closed
