"""Política de proveedores LLM en webhook frente a desarrollo local."""

from unittest.mock import Mock

import src.brain as brain_module


def test_webhook_mode_uses_gemini_without_legacy_fallbacks(monkeypatch):
    monkeypatch.setattr(brain_module, "WEBHOOK_MODE", True)
    monkeypatch.setattr(brain_module, "GROQ_API_KEY", "groq-key")
    monkeypatch.setattr(brain_module, "OPENROUTER_API_KEY", "openrouter-key")
    brain = brain_module.RankingBrain()
    brain.client = object()
    brain._generate_gemini = Mock(return_value=None)
    brain._generate_openai_compat = Mock()

    assert brain.groq_key is None
    assert brain.openrouter_key is None
    assert brain._generate("consulta") is None
    brain._generate_openai_compat.assert_not_called()
