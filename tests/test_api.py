"""Tests for the public library API (ENH-005).

All offline: ``fetch_url`` and ``html_to_markdown`` are patched at their use
site (``par_scrape.runner``), and the conftest ``db_path`` fixture redirects the
queue DB to a tmp path so ``~/.par_scrape/jobs.sqlite`` is never touched.
"""

import pytest

from par_scrape import PageResult, ScrapeResult, scrape
from par_scrape.enums import OutputFormat, PageStatus
from par_scrape.exceptions import CrawlConfigError, ProviderConfigError

CANNED_HTML = "<html><body><p>real content</p></body></html>"


def _patch_fetch(mocker, html: str = CANNED_HTML):
    mocker.patch("par_scrape.runner.fetch_url", return_value=[html])
    mocker.patch("par_scrape.runner.html_to_markdown", side_effect=lambda raw, **_kw: raw)


def test_scrape_is_callable():
    assert callable(scrape)


def test_scrape_markdown_only_writes_file_and_returns_result(tmp_path, db_path, mocker):
    _patch_fetch(mocker)
    build_chat = mocker.patch("par_scrape.runner.LlmConfig.build_chat_model")
    result = scrape("https://example.com/page", output_folder=tmp_path)
    build_chat.assert_not_called()

    assert isinstance(result, ScrapeResult)
    assert result.ok
    assert len(result.pages) == 1
    page = result.pages[0]
    assert isinstance(page, PageResult)
    assert page.status == PageStatus.COMPLETED
    assert page.error_message is None
    assert OutputFormat.MARKDOWN in page.file_paths
    assert page.file_paths[OutputFormat.MARKDOWN].exists()
    assert "real content" in page.file_paths[OutputFormat.MARKDOWN].read_text(encoding="utf-8")


def test_scrape_quiet_produces_no_stdout(tmp_path, db_path, mocker, capsys):
    _patch_fetch(mocker)
    scrape("https://example.com/page", output_folder=tmp_path, quiet=True)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_scrape_bad_provider_raises(tmp_path, db_path):
    with pytest.raises(ProviderConfigError):
        scrape(
            "https://example.com/page",
            ai_provider="not_a_real_provider",
            output_formats=[OutputFormat.JSON],
            output_folder=tmp_path,
        )


def test_scrape_llm_format_without_provider_raises(tmp_path, db_path):
    with pytest.raises(CrawlConfigError):
        scrape("https://example.com/page", output_formats=[OutputFormat.JSON], output_folder=tmp_path)


def test_scrape_fetch_error_surfaces_as_error_page(tmp_path, db_path, mocker):
    mocker.patch("par_scrape.runner.fetch_url", side_effect=RuntimeError("network down"))
    result = scrape("https://example.com/page", output_folder=tmp_path)

    assert not result.ok
    assert len(result.pages) == 1
    page = result.pages[0]
    assert page.status == PageStatus.ERROR
    assert page.error_message


@pytest.mark.parametrize("requested, expected", [(None, "gpt-6.1-terra"), ("gpt-6-luna", "gpt-6-luna")])
def test_scrape_structured_openai_responses(tmp_path, db_path, mocker, monkeypatch, requested, expected):
    """Exercise actual Core request construction and parsing without a paid request."""
    import json

    import httpx2

    _patch_fetch(mocker, "<p>Reef: $42</p>")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    requests = []

    def send(_client, request, **_kwargs):
        requests.append(request)
        assert request.url.path == "/v1/responses"
        payload = json.loads(request.content)
        assert payload["model"] == expected
        assert payload["store"] is False
        assert payload["text"]["format"]["type"] == "json_schema"
        return httpx2.Response(
            200,
            json={
                "object": "response",
                "id": "resp_json",
                "created_at": 0,
                "model": expected,
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "id": "msg_1",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"listings":[{"title":"Reef","price":"$42"}]}',
                                "annotations": [],
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13},
            },
            request=request,
        )

    monkeypatch.setattr(httpx2.Client, "send", send)
    result = scrape(
        "https://example.com/page",
        fields=["title", "price"],
        ai_provider="openai",
        model=requested,
        output_formats=[OutputFormat.JSON, OutputFormat.CSV, OutputFormat.EXCEL],
        output_folder=tmp_path,
    )
    assert result.ok, (result.pages, [(str(req.url), json.loads(req.content)) for req in requests])
    assert len(requests) == 1
    page = result.pages[0]
    assert "Reef" in page.file_paths[OutputFormat.MARKDOWN].read_text(encoding="utf-8")
    assert json.loads(page.file_paths[OutputFormat.JSON].read_text(encoding="utf-8")) == {
        "listings": [{"title": "Reef", "price": "$42"}]
    }
    assert page.file_paths[OutputFormat.CSV].exists()
    assert page.file_paths[OutputFormat.EXCEL].exists()


def test_retired_github_requires_explicit_endpoint_and_model(tmp_path, db_path, mocker):
    fetch = mocker.patch("par_scrape.runner.fetch_url")
    with pytest.raises(CrawlConfigError):
        scrape(
            "https://example.com/page", ai_provider="github", output_formats=[OutputFormat.JSON], output_folder=tmp_path
        )
    fetch.assert_not_called()
