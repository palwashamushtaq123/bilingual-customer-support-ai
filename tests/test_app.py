from unittest.mock import patch, MagicMock
import pytest
import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as client:
        yield client


def test_home_page_loads(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"ResolveFlow Enterprise Support" in response.data


def test_health_check(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_empty_message_returns_400(client):
    response = client.post("/chat", json={"message": "   "})
    assert response.status_code == 400
    assert "error" in response.get_json()


def test_chat_success_and_memory(client):
    fake_choice = MagicMock()
    fake_choice.message.content = "Aap ka masla samajh gaya hoon, billing team check kar rahi hai."
    fake_resp = MagicMock()
    fake_resp.choices = [fake_choice]

    with patch.object(app_module, "get_api_keys", return_value=["key1", "key2"]), \
         patch.object(app_module, "Groq") as mock_groq:
        mock_instance = mock_groq.return_value
        mock_instance.chat.completions.create.return_value = fake_resp

        res1 = client.post("/chat", json={"message": "Mera billing issue hai", "tone": "billing", "priority": "high"})
        assert res1.status_code == 200
        assert "billing" in res1.get_json()["reply"]

        res2 = client.post("/chat", json={"message": "Ab agla step kya hai?"})
        assert res2.status_code == 200
        sent_messages = mock_instance.chat.completions.create.call_args.kwargs["messages"]
        assert any("billing issue" in m.get("content", "") for m in sent_messages)


def test_reset_clears_session(client):
    with client.session_transaction() as sess:
        sess["history"] = [{"role": "user", "content": "Old message"}]

    res = client.post("/reset")
    assert res.status_code == 200
    assert res.get_json()["status"] == "cleared"