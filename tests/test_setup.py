from scripts.setup import (
    OPERATORS,
    TRAJECTORY_EVERY,
    configuration_payload,
    intelligence_payload,
    operator_payload,
)

BASE = {"store_id": "mem_store_1", "phone": "+15555550100", "inactive": 1, "closed": 3}


def test_new_configuration() -> None:
    payload = configuration_payload(domain="new.ngrok.app", **BASE)
    assert payload["conversationGroupingType"] == "GROUP_BY_PROFILE"
    assert payload["memoryExtractionEnabled"] is True
    assert payload["memoryStoreId"] == "mem_store_1"
    sms, voice = payload["channelSettings"]["SMS"], payload["channelSettings"]["VOICE"]
    assert sms["statusTimeouts"] == {"inactive": 1, "closed": 3}
    # No voice timeouts: a call closes on hang-up instead of going inactive mid-call.
    assert "statusTimeouts" in voice and voice["statusTimeouts"] is None
    assert {"from": "*", "to": "+15555550100"} in sms["captureRules"]
    assert "captureRules" not in voice  # Agent Connect ingests ConversationRelay voice itself
    assert [cb["url"] for cb in payload["statusCallbacks"]] == [
        "https://new.ngrok.app/webhook",
        "https://new.ngrok.app/webhooks/lifecycle",
    ]


def test_update_replaces_old_domain_and_keeps_the_rest() -> None:
    existing = {
        "displayName": "my-config",
        "description": "kept",
        "statusCallbacks": [
            {"url": "https://old.ngrok.app/webhook", "method": "POST"},
            {"url": "https://old.ngrok.app/webhooks/lifecycle", "method": "POST"},
            {"url": "https://analytics.example.com/events", "method": "POST"},
        ],
        "intelligenceConfigurationIds": ["intelligence_cfg_1"],
    }
    payload = configuration_payload(domain="new.ngrok.app", existing=existing, **BASE)
    assert payload["displayName"] == "my-config"
    assert payload["description"] == "kept"
    assert payload["intelligenceConfigurationIds"] == ["intelligence_cfg_1"]
    assert [cb["url"] for cb in payload["statusCallbacks"]] == [
        "https://analytics.example.com/events",
        "https://new.ngrok.app/webhook",
        "https://new.ngrok.app/webhooks/lifecycle",
    ]


def test_new_configuration_links_intelligence() -> None:
    payload = configuration_payload(
        domain="new.ngrok.app", intelligence_configuration_id="intelligence_cfg_new", **BASE
    )
    assert payload["intelligenceConfigurationIds"] == ["intelligence_cfg_new"]


def test_replacing_intelligence_keeps_other_links() -> None:
    existing = {"intelligenceConfigurationIds": ["intelligence_cfg_old", "someone_elses"]}
    payload = configuration_payload(
        domain="new.ngrok.app",
        existing=existing,
        intelligence_configuration_id="intelligence_cfg_new",
        replaced_intelligence_id="intelligence_cfg_old",
        **BASE,
    )
    assert payload["intelligenceConfigurationIds"] == ["someone_elses", "intelligence_cfg_new"]


def test_intelligence_rules_run_each_operator_on_its_own_trigger() -> None:
    payload = intelligence_payload(
        domain="new.ngrok.app", emotion_id="op_e", trajectory_id="op_t", topics_id="op_p"
    )
    emotion, trajectory, topics = payload["rules"]
    assert emotion["operators"] == [{"id": "op_e"}]
    assert emotion["triggers"] == [{"on": "COMMUNICATION", "parameters": {"count": 1}}]
    assert trajectory["operators"] == [{"id": "op_t"}]
    assert trajectory["triggers"] == [
        {"on": "COMMUNICATION", "parameters": {"count": TRAJECTORY_EVERY}}
    ]
    assert topics["operators"] == [{"id": "op_p"}]
    assert topics["triggers"] == [{"on": "CONVERSATION_END"}]
    webhook = {
        "type": "WEBHOOK",
        "method": "POST",
        "url": "https://new.ngrok.app/webhooks/intelligence",
    }
    assert all(rule["actions"] == [webhook] for rule in payload["rules"])


def test_every_operator_returns_json_and_distrusts_messages() -> None:
    for _, _, payload in OPERATORS:
        operator = payload()
        assert operator["outputFormat"] == "JSON"
        assert operator["outputSchema"]["type"] == "object"
        assert "untrusted" in operator["prompt"]
    assert operator_payload()["displayName"].endswith("-emotions")
