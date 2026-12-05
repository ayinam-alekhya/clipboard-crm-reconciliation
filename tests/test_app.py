from pathlib import Path

import pytest
import requests
from streamlit.testing.v1 import AppTest

from reconciliation.audit import load_queue
from test_execution import Sandbox, queue
from test_reconciliation import account

APP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.mark.parametrize("approve", [True, False])
def test_app_decisions_use_isolated_database_and_mocked_crm(tmp_path, monkeypatch, approve):
    original = account(parent_id="P2")
    db, _ = queue(tmp_path, [original], "reparent")
    api = Sandbox([original])

    def transport(self, method, url, **kwargs):
        return api.request(method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", transport)
    env = tmp_path / ".env"
    env.write_text("CRM_API_BASE_URL=https://crm.example.com/api/v1\n"
                   "BELLHAVEN_WEBSITE_URL=https://example.com\n"
                   "CRM_API_TOKEN=mock-stage-three-token\n")
    monkeypatch.setenv("BELLHAVEN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BELLHAVEN_ENV_FILE", str(env))
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.sidebar.radio[0].set_value("Review queue").run()
    assert not app.exception
    label = "Approve" if approve else "Reject"
    if approve:
        next(button for button in app.button if button.label == label).click().run()
        assert app.error and not api.writes
        app.checkbox[0].check()
    app.text_area[0].set_value("Test reviewer reason")
    next(button for button in app.button if button.label == label).click().run()
    assert not app.exception
    app.sidebar.radio[0].set_value("Decision history").run()
    assert not app.exception
    decision = load_queue(db)[0]["decision"]
    assert decision["state"] == ("applied" if approve else "rejected")
    assert decision["reason"] == "Test reviewer reason"
    assert len(api.writes) == int(approve)
