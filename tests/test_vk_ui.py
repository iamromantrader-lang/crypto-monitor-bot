import json
from decimal import Decimal

import pytest

from crypto_monitor_bot.bot.formatting import fmt_number, split_message
from crypto_monitor_bot.bot.keyboards import keyboard
from crypto_monitor_bot.config import Settings


def test_keyboards_and_formatting():
    for section in ('menu', 'navigation', 'portfolio', 'favorites', 'settings', 'periods', 'confirm', 'popular'):
        data = json.loads(keyboard(section))
        assert len(data['buttons']) <= 10
        assert all(len(row) <= 5 for row in data['buttons'])
        assert all('action' in button['action']['payload'] for row in data['buttons'] for button in row)
    assert fmt_number(Decimal('0.000000000123')) != '0'
    assert fmt_number(None) == 'недоступно'
    assert max(map(len, split_message('x' * 9000))) <= 4096


def test_missing_vk_token(monkeypatch):
    monkeypatch.setattr('crypto_monitor_bot.config.load_dotenv', lambda: None)
    monkeypatch.delenv('VK_BOT_TOKEN', raising=False)
    with pytest.raises(ValueError, match='VK_BOT_TOKEN'):
        Settings.from_env(require_vk_token=True)
