"""Offline tests for SOAP WS-Security XML Signature."""

from __future__ import annotations

import copy
import datetime as dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree
from pydantic import ValidationError
from requests import Response
from zeep.transports import Transport as ZeepTransport
from zeep.wsdl.bindings.http import HttpGetBinding

from legacy2mcp.adapters import soap_adapter
from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.soap_adapter import SoapAdapter
from legacy2mcp.config import (
    AdapterConfig,
    AuditConfig,
    Legacy2McpConfig,
    SecurityConfig,
    ServerConfig,
    SoapAdapterSettings,
)
from legacy2mcp.server import Legacy2McpApp
from tests.mock_soap_service import WSDL

SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
DS = "http://www.w3.org/2000/09/xmldsig#"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
FIXTURES = Path(__file__).parent / "fixtures" / "wsse"
CLIENT_KEY = FIXTURES / "TEST-ONLY-client.key"
CLIENT_CERT = FIXTURES / "TEST-ONLY-client.crt"
SERVICE_KEY = FIXTURES / "TEST-ONLY-service.key"
SERVICE_CERT = FIXTURES / "TEST-ONLY-service.crt"


def _set_signature_env(monkeypatch) -> None:
    monkeypatch.setenv("SOAP_SIGNING_KEY", str(CLIENT_KEY))
    monkeypatch.setenv("SOAP_SIGNING_CERT", str(CLIENT_CERT))
    monkeypatch.setenv("SOAP_SERVICE_CERT", str(SERVICE_CERT))
    monkeypatch.setenv("SOAP_SERVICE_KEY", str(SERVICE_KEY))


def _settings(
    *,
    verify_response: bool = True,
    username_token: bool = False,
    wsdl_url: str = "https://example.test/calculator?wsdl",
) -> SoapAdapterSettings:
    wsse: dict[str, object] = {
        "signature": {
            "key_env": "SOAP_SIGNING_KEY",
            "cert_env": "SOAP_SIGNING_CERT",
            "verify_response_signature": verify_response,
            "timestamp_ttl_seconds": 300,
        }
    }
    if verify_response:
        wsse["signature"]["response_cert_env"] = "SOAP_SERVICE_CERT"  # type: ignore[index]
    if username_token:
        wsse["username_token"] = {
            "username": "message-reader",
            "password_env": "SOAP_WSSE_PASSWORD",
            "digest": False,
        }
    return SoapAdapterSettings.model_validate({"wsdl_url": wsdl_url, "wsse": wsse})


def _username_only_settings(
    *, wsdl_url: str = "https://example.test/calculator?wsdl"
) -> SoapAdapterSettings:
    return SoapAdapterSettings.model_validate(
        {
            "wsdl_url": wsdl_url,
            "wsse": {
                "username_token": {
                    "username": "message-reader",
                    "password_env": "SOAP_WSSE_PASSWORD",
                    "digest": False,
                }
            },
        }
    )


def _envelope(value: str = "5") -> etree._Element:
    return etree.fromstring(
        f"""<soap:Envelope xmlns:soap="{SOAP_ENV}">
  <soap:Header/>
  <soap:Body><Result>{value}</Result></soap:Body>
</soap:Envelope>""".encode()
    )


def _apply(plugin, envelope):
    if isinstance(plugin, list):
        for item in plugin:
            envelope, _ = item.apply(envelope, {})
        return envelope
    envelope, _ = plugin.apply(envelope, {})
    return envelope


def _wsu_id(element) -> str | None:
    return element.get(f"{{{WSU}}}Id")


def _response_signer(monkeypatch, *, use_client_key: bool = False):
    key = CLIENT_KEY if use_client_key else SERVICE_KEY
    cert = CLIENT_CERT if use_client_key else SERVICE_CERT
    monkeypatch.setenv("SOAP_RESPONSE_KEY", str(key))
    monkeypatch.setenv("SOAP_RESPONSE_CERT", str(cert))
    settings = SoapAdapterSettings.model_validate(
        {
            "wsdl_url": "https://service.example.test/service?wsdl",
            "wsse": {
                "signature": {
                    "key_env": "SOAP_RESPONSE_KEY",
                    "cert_env": "SOAP_RESPONSE_CERT",
                    "verify_response_signature": False,
                }
            },
        }
    )
    return SoapAdapter("response", settings)._build_wsse()


def test_response_certificate_is_required_when_verification_is_enabled():
    with pytest.raises(ValidationError, match="response_cert_env"):
        SoapAdapterSettings.model_validate(
            {
                "wsdl_url": "https://example.test/service?wsdl",
                "wsse": {
                    "signature": {
                        "key_env": "SOAP_SIGNING_KEY",
                        "cert_env": "SOAP_SIGNING_CERT",
                    }
                },
            }
        )


def test_signature_settings_reject_unknown_keys():
    with pytest.raises(ValidationError):
        SoapAdapterSettings.model_validate(
            {
                "wsdl_url": "https://example.test/service?wsdl",
                "wsse": {
                    "signature": {
                        "key_env": "SOAP_SIGNING_KEY",
                        "cert_env": "SOAP_SIGNING_CERT",
                        "verify_response_signature": False,
                        "inline_key": "must-not-be-accepted",
                    }
                },
            }
        )


def test_response_certificate_errors_name_the_env_var_not_the_path(
    tmp_path, monkeypatch
):
    _set_signature_env(monkeypatch)
    missing = tmp_path / "secret-location" / "service.crt"
    monkeypatch.setenv("SOAP_SERVICE_CERT", str(missing))
    signature = _settings().wsse.signature

    with pytest.raises(ValueError, match="SOAP_SERVICE_CERT") as error:
        signature.resolve()

    assert str(missing) not in str(error.value)


def test_missing_xmlsec_has_a_clean_install_error(monkeypatch):
    _set_signature_env(monkeypatch)
    monkeypatch.setitem(sys.modules, "xmlsec", None)

    with pytest.raises(AdapterError, match=r"legacy2mcp\[wsse\]"):
        SoapAdapter("secure", _settings())._build_wsse()


def test_signature_alone_signs_body_and_fresh_timestamp_with_sha256(monkeypatch):
    xmlsec = pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    plugin = SoapAdapter("secure", _settings())._build_wsse()

    envelope = _apply(plugin, _envelope())
    body = envelope.find(f"{{{SOAP_ENV}}}Body")
    timestamp = envelope.find(f".//{{{WSU}}}Timestamp")
    assert timestamp is not None
    created = timestamp.find(f"{{{WSU}}}Created")
    expires = timestamp.find(f"{{{WSU}}}Expires")
    references = envelope.findall(f".//{{{DS}}}Reference")
    reference_uris = {item.get("URI") for item in references}

    assert dt.datetime.fromisoformat(expires.text) - dt.datetime.fromisoformat(
        created.text
    ) == dt.timedelta(seconds=300)
    assert envelope.find(f".//{{{WSSE}}}UsernameToken") is None
    assert reference_uris == {
        f"#{_wsu_id(body)}",
        f"#{_wsu_id(timestamp)}",
    }
    assert envelope.find(f".//{{{DS}}}SignatureMethod").get("Algorithm") == (
        xmlsec.Transform.RSA_SHA256.href
    )
    assert {
        item.get("Algorithm") for item in envelope.findall(f".//{{{DS}}}DigestMethod")
    } == {xmlsec.Transform.SHA256.href}


def test_username_token_precedes_signature_plugin_but_is_not_signed(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    plugins = SoapAdapter("secure", _settings(username_token=True))._build_wsse()

    assert [type(item).__name__ for item in plugins] == [
        "UsernameToken",
        "ServiceVerifyingSignature",
    ]
    envelope = _apply(plugins, _envelope())
    username_token = envelope.find(f".//{{{WSSE}}}UsernameToken")
    timestamp = envelope.find(f".//{{{WSU}}}Timestamp")
    body = envelope.find(f"{{{SOAP_ENV}}}Body")
    reference_uris = {
        item.get("URI") for item in envelope.findall(f".//{{{DS}}}Reference")
    }

    assert username_token is not None
    assert timestamp is not None
    assert username_token.get(f"{{{WSU}}}Id") is None
    assert reference_uris == {
        f"#{_wsu_id(body)}",
        f"#{_wsu_id(timestamp)}",
    }


def test_response_signed_by_service_certificate_is_accepted(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    response = _apply(_response_signer(monkeypatch), _envelope())

    assert verifier.verify(response) is response


def test_response_signed_by_client_key_is_rejected(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    response = _apply(
        _response_signer(monkeypatch, use_client_key=True),
        _envelope(),
    )

    with pytest.raises(AdapterError, match="response signature verification failed"):
        verifier.verify(response)


@pytest.mark.parametrize("response_kind", ["unsigned", "tampered"])
def test_unsigned_or_tampered_response_is_rejected(monkeypatch, response_kind):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    response = _envelope()
    if response_kind == "tampered":
        response = _apply(_response_signer(monkeypatch), response)
        response.find(".//Result").text = "changed"

    with pytest.raises(AdapterError, match="response signature verification failed"):
        verifier.verify(response)


def test_unsigned_response_requires_explicit_verification_opt_out(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings(verify_response=False))._build_wsse()
    response = _envelope()

    assert verifier.verify(response) is response


def test_valid_signature_that_does_not_cover_consumed_body_is_rejected(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    response = _apply(_response_signer(monkeypatch), _envelope("signed"))
    header = response.find(f"{{{SOAP_ENV}}}Header")
    signed_body = response.find(f"{{{SOAP_ENV}}}Body")
    response.remove(signed_body)
    header.append(signed_body)
    forged_body = etree.Element(f"{{{SOAP_ENV}}}Body")
    etree.SubElement(forged_body, "Result").text = "forged"
    response.append(forged_body)

    with pytest.raises(AdapterError, match="response signature verification failed"):
        verifier.verify(response)


def test_response_with_sha1_signature_is_rejected(monkeypatch):
    xmlsec = pytest.importorskip("xmlsec")
    from zeep.wsse.signature import Signature

    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    weak_signer = Signature(
        str(SERVICE_KEY),
        str(SERVICE_CERT),
        signature_method=xmlsec.Transform.RSA_SHA1,
        digest_method=xmlsec.Transform.SHA1,
    )
    response = _apply(weak_signer, _envelope())

    with pytest.raises(AdapterError, match="response signature verification failed"):
        verifier.verify(response)


def test_extra_signature_outside_security_header_is_rejected(monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    verifier = SoapAdapter("secure", _settings())._build_wsse()
    response = _apply(_response_signer(monkeypatch), _envelope())
    header = response.find(f"{{{SOAP_ENV}}}Header")
    valid_signature = header.find(f".//{{{DS}}}Signature")
    header.insert(0, copy.deepcopy(valid_signature))

    with pytest.raises(AdapterError, match="response signature verification failed"):
        verifier.verify(response)


def test_password_text_rejects_an_http_wsdl_before_fetch(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    settings = _username_only_settings(
        wsdl_url="http://example.test/service?wsdl",
    )

    with pytest.raises(AdapterError, match="HTTPS or local WSDL"):
        SoapAdapter("secure", settings)._get_client()


def test_password_text_rejects_an_http_service_address(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    port = SimpleNamespace(binding_options={"address": "http://example.test/service"})
    service = SimpleNamespace(ports={"SoapPort": port})
    client = SimpleNamespace(wsdl=SimpleNamespace(services={"Service": service}))
    monkeypatch.setattr(soap_adapter.zeep, "Client", lambda *args, **kwargs: client)

    with pytest.raises(AdapterError, match="HTTPS service addresses"):
        SoapAdapter(
            "secure",
            _username_only_settings(),
        )._get_client()


def test_password_text_rejects_https_to_http_redirect_before_following(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    captured = {}
    port = SimpleNamespace(binding_options={"address": "https://example.test/service"})
    service = SimpleNamespace(ports={"SoapPort": port})
    client = SimpleNamespace(wsdl=SimpleNamespace(services={"Service": service}))

    class CapturingTransport:
        def __init__(self, session, timeout):
            captured["session"] = session

    monkeypatch.setattr(soap_adapter, "Transport", CapturingTransport)
    monkeypatch.setattr(soap_adapter.zeep, "Client", lambda *args, **kwargs: client)
    SoapAdapter("secure", _username_only_settings())._get_client()
    response = Response()
    response.status_code = 307
    response.url = "https://example.test/service"
    response.headers["Location"] = "http://example.test/insecure"

    with pytest.raises(AdapterError, match="HTTPS-to-HTTP redirect"):
        captured["session"].get_redirect_target(response)


def test_wsse_discovery_skips_non_soap_bindings(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    binding = HttpGetBinding(None, None, None)
    binding._operations = {"GetRecord": SimpleNamespace()}
    port = SimpleNamespace(binding=binding, binding_options={"address": "https://example.test"})
    service = SimpleNamespace(ports={"HttpPort": port})
    client = SimpleNamespace(wsdl=SimpleNamespace(services={"Service": service}))
    adapter = SoapAdapter("secure", _username_only_settings())
    adapter._client = client

    assert adapter.discover_tools() == []


@pytest.mark.asyncio
async def test_wsse_invocation_uses_the_discovered_service_and_port(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    proxy = SimpleNamespace(GetRecord=lambda **kwargs: {"value": kwargs["value"]})
    client = SimpleNamespace(bind=lambda service, port: proxy)
    adapter = SoapAdapter("secure", _username_only_settings())
    adapter._client = client
    adapter._tool_index["secure_GetRecord"] = (
        "ExactService",
        "ExactSoapPort",
        "GetRecord",
        None,
    )

    assert await adapter.invoke("secure_GetRecord", {"value": 7}) == {"value": 7}


def test_empty_include_operations_keeps_existing_expose_all_behavior(monkeypatch):
    endpoint = "https://service.example.test/calculator"

    class WsdlOnlyTransport(ZeepTransport):
        def load(self, url):
            return WSDL.replace("{ENDPOINT}", endpoint).encode()

    monkeypatch.setattr(soap_adapter, "Transport", WsdlOnlyTransport)
    settings = SoapAdapterSettings.model_validate(
        {"wsdl_url": f"{endpoint}?wsdl", "include_operations": []}
    )

    assert {tool.name for tool in SoapAdapter("calc", settings).discover_tools()} == {
        "calc_Add",
        "calc_Subtract",
        "calc_Multiply",
        "calc_Divide",
    }


@pytest.mark.asyncio
async def test_signed_server_call_is_audited_without_wsse_secrets(tmp_path, monkeypatch):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    endpoint = "https://service.example.test/calculator"
    response_signer = _response_signer(monkeypatch)

    class SignedResponseTransport(ZeepTransport):
        def load(self, url):
            return WSDL.replace("{ENDPOINT}", endpoint).encode()

        def post_xml(self, address, envelope, headers):
            response_envelope = etree.fromstring(
                f"""<soap:Envelope xmlns:soap="{SOAP_ENV}">
  <soap:Header/>
  <soap:Body>
    <AddResponse xmlns="http://legacy2mcp.example/calculator">
      <AddResult>5</AddResult>
    </AddResponse>
  </soap:Body>
</soap:Envelope>""".encode()
            )
            response = Response()
            response.status_code = 200
            response.headers["Content-Type"] = "text/xml; charset=utf-8"
            response._content = etree.tostring(_apply(response_signer, response_envelope))
            return response

    monkeypatch.setattr(soap_adapter, "Transport", SignedResponseTransport)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[
            AdapterConfig(
                id="calc",
                type="soap",
                config={
                    "wsdl_url": f"{endpoint}?wsdl",
                    "include_operations": ["Add"],
                    "wsse": {
                        "signature": {
                            "key_env": "SOAP_SIGNING_KEY",
                            "cert_env": "SOAP_SIGNING_CERT",
                            "response_cert_env": "SOAP_SERVICE_CERT",
                        }
                    },
                },
            )
        ],
        security=SecurityConfig(
            audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))
        ),
    )
    app = Legacy2McpApp(config)

    result = await app._dispatch("calc_Add", {"intA": 2, "intB": 3})
    audit_text = (tmp_path / "audit.log").read_text(encoding="utf-8")

    assert json.loads(result[0].text) == {"AddResult": 5}
    assert "tool_call_start" in audit_text
    assert "tool_call_success" in audit_text
    assert str(CLIENT_KEY) not in audit_text
    assert str(SERVICE_CERT) not in audit_text
    app.close()


@pytest.mark.parametrize("status_code", [201, 202])
@pytest.mark.asyncio
async def test_empty_success_response_fails_verification_and_is_audited(
    tmp_path, monkeypatch, status_code
):
    pytest.importorskip("xmlsec")
    _set_signature_env(monkeypatch)
    endpoint = "https://service.example.test/calculator"

    class EmptyResponseTransport(ZeepTransport):
        def load(self, url):
            return WSDL.replace("{ENDPOINT}", endpoint).encode()

        def post_xml(self, address, envelope, headers):
            response = Response()
            response.status_code = status_code
            response._content = b""
            return response

    monkeypatch.setattr(soap_adapter, "Transport", EmptyResponseTransport)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[
            AdapterConfig(
                id="calc",
                type="soap",
                config={
                    "wsdl_url": f"{endpoint}?wsdl",
                    "include_operations": ["Add"],
                    "wsse": {
                        "signature": {
                            "key_env": "SOAP_SIGNING_KEY",
                            "cert_env": "SOAP_SIGNING_CERT",
                            "response_cert_env": "SOAP_SERVICE_CERT",
                        }
                    },
                },
            )
        ],
        security=SecurityConfig(
            audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))
        ),
    )
    app = Legacy2McpApp(config)

    with pytest.raises(ValueError, match="requires a signed response body"):
        await app._dispatch("calc_Add", {"intA": 2, "intB": 3})

    audit_text = (tmp_path / "audit.log").read_text(encoding="utf-8")
    assert "tool_call_error" in audit_text
    assert "tool_call_success" not in audit_text
    app.close()
