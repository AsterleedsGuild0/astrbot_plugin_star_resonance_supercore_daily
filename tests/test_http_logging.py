from __future__ import annotations

import logging

from core.http_logging import log_request, log_response, request_url


def test_request_url_keeps_flow_parameters_and_redacts_auth_parameters():
    url = request_url(
        "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
        {"flowId": "522121", "actId": "31015", "access_token": "secret"},
    )

    assert "flowId=522121" in url
    assert "actId=31015" in url
    assert "access_token=%5BREDACTED%5D" in url
    assert "secret" not in url


def test_http_logs_expose_diagnostics_without_credentials(caplog):
    caplog.set_level(logging.DEBUG, logger="astrbot")
    url, started = log_request(
        "POST",
        "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
        params={"flowId": "522121", "actId": "31015"},
        headers={"T-ACCESS-TOKEN": "secret-token", "T-APPID": "101813972"},
        body={"flow_id": 522121, "data": {"nickname": "测试"}},
    )
    log_response(
        "POST",
        url,
        200,
        started,
        body={"ret": 0, "access_token": "response-secret", "data": {"points": "1"}},
    )

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "http_request method=POST" in text
    assert "flowId=522121" in text
    assert "flow_id" in text
    assert "points" in text
    assert "secret-token" not in text
    assert "response-secret" not in text
    assert "[REDACTED]" in text
