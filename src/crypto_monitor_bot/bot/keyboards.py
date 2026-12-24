"""VK keyboards with stable action identifiers and bounded button counts."""

from vkbottle import Keyboard, Text


SECTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "menu": (
        ("💰 Курсы криптовалют", "price"), ("🏆 Топ-10 монет", "top"),
        ("🌐 Обзор рынка", "market"), ("📈 Анализ монеты", "coin"),
        ("💼 Мой портфель", "portfolio"), ("🔔 Уведомления", "alerts"),
        ("⭐ Избранное", "favorites"), ("⚙️ Настройки", "settings"),
        ("❓ Помощь", "help"),
    ),
    "navigation": (("◀️ Назад", "back"), ("✖️ Отмена", "cancel"), ("🏠 Главное меню", "menu")),
    "alerts": (("➕ Создать уведомление", "alert_create"), ("📋 Активные уведомления", "alert_active"),
               ("📜 История срабатываний", "alert_history"), ("✖️ Отменить уведомление", "alert_cancel")),
    "alert_currency": (("USD", "alert_usd"), ("RUB", "alert_rub")),
    "alert_condition": (("Цена выше или равна", "alert_above"), ("Цена ниже или равна", "alert_below")),
    "portfolio": (
        ("➕ Добавить покупку", "buy"), ("➖ Добавить продажу", "sell"),
        ("📜 История операций", "history"), ("📊 Структура портфеля", "allocation"),
        ("💵 Прибыль и убыток", "pnl"),
    ),
    "favorites": (("⭐ Добавить монету", "favorite_add"), ("Удалить монету", "favorite_remove"),
                  ("📋 Список", "favorite_list")),
    "settings": (("USD", "currency_usd"), ("RUB", "currency_rub")),
    "periods": (("1 день", "days_1"), ("7 дней", "days_7"), ("30 дней", "days_30"),
                ("90 дней", "days_90")),
    "confirm": (("✅ Подтвердить", "confirm"), ("✖️ Отмена", "cancel")),
    "popular": (("Bitcoin", "coin_bitcoin"), ("Ethereum", "coin_ethereum"),
                ("Solana", "coin_solana"), ("Ввести ID", "coin_manual")),
}


def keyboard(section: str = "menu", *, token: str | None = None) -> str:
    """Return a regular VK keyboard, at most five buttons per row and ten rows."""
    if section not in SECTIONS:
        raise ValueError("Unknown keyboard section")
    buttons = list(SECTIONS[section])
    if section not in ("menu", "navigation", "confirm"):
        buttons.extend(SECTIONS["navigation"])
    board = Keyboard()
    for index, (label, action) in enumerate(buttons):
        if index and index % 3 == 0:
            board.row()
        board.add(Text(label, payload={"action": action, **({"token": token} if action == "confirm" and token else {})}))
    return board.get_json()
