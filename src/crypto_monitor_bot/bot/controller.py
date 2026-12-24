"""Token-independent VK conversation controller."""

import asyncio
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from crypto_monitor_bot.clients.coingecko import CoinGeckoError, CoinGeckoRateLimitError
from crypto_monitor_bot.services.market import MarketDataError, UnknownCoinError
from crypto_monitor_bot.storage.repositories import InsufficientBalanceError
from .keyboards import keyboard
from .formatting import fmt_number, fmt_time

POPULAR = {"bitcoin", "ethereum", "solana", "toncoin"}
COMMANDS = {"/start": "menu", "/menu": "menu", "/price": "price", "/top": "top",
            "/market": "market", "/coin": "coin", "/portfolio": "portfolio",
            "/favorites": "favorites", "/settings": "settings", "/help": "help", "/cancel": "cancel"}


@dataclass(frozen=True)
class BotReply:
    text: str
    keyboard: str | None = None


@dataclass
class Dialog:
    step: str
    data: dict[str, Any] = field(default_factory=dict)
    token: str = ""


class BotController:
    def __init__(self, market, portfolio, store):
        self.market, self.portfolio, self.store = market, portfolio, store
        self._states: dict[int, Dialog] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._seen: set[tuple[int, str]] = set()

    def _reply(self, text: str, section: str = "navigation") -> BotReply:
        return BotReply(text, keyboard(section))

    async def handle(self, user_id: int, text: str = "", payload: dict | None = None,
                     event_id: str | None = None, is_private: bool = True) -> BotReply:
        if not is_private:
            return BotReply("Бот работает только в личных сообщениях сообщества.")
        async with self._locks.setdefault(user_id, asyncio.Lock()):
            if event_id and (user_id, event_id) in self._seen:
                return BotReply("")
            if event_id:
                self._seen.add((user_id, event_id))
            try:
                return await self._handle(user_id, text.strip(), payload or {})
            except CoinGeckoRateLimitError:
                return self._reply("CoinGecko временно ограничил запросы. Попробуйте позже.")
            except CoinGeckoError:
                return self._reply("Не удалось получить данные CoinGecko. Попробуйте позже.")
            except (MarketDataError, ValueError) as error:
                return self._reply(str(error) if isinstance(error, UnknownCoinError) else "Данные недоступны или ввод некорректен.")

    async def _handle(self, user_id: int, text: str, payload: dict) -> BotReply:
        action = payload.get("action") if isinstance(payload.get("action"), str) else None
        command, _, argument = text.partition(" ")
        if command.lower() in COMMANDS:
            action = COMMANDS[command.lower()]
        if text.lower() == "начать":
            action = "menu"
        if action in ("menu", "cancel"):
            self._states.pop(user_id, None)
            return self._reply("Главное меню: Курсы криптовалют, Топ-10, Обзор рынка и другие разделы.", "menu")
        if action == "back":
            self._states.pop(user_id, None)
            return self._reply("Главное меню: Курсы криптовалют, Топ-10, Обзор рынка и другие разделы.", "menu")
        if action == "help":
            return self._reply("Помощь. Команды: /price, /top, /market, /coin, /portfolio, /favorites, /settings, /help, /cancel. Для монет используйте точный CoinGecko ID.", "menu")
        if action == "alerts":
            return self._reply("Ценовые уведомления будут доступны позднее.", "menu")
        if action == "top":
            currency = await self.store.get_currency(user_id)
            rows = await self.market.top10(currency.lower())
            lines = ["🏆 Топ-10 монет"] + [f"{r.rank or '—'}. {r.name} ({r.symbol.upper()}) · {fmt_number(r.price)} {currency} · кап. {fmt_number(r.market_cap)} · объём 24ч {fmt_number(r.volume_24h)} · 24ч {fmt_number(r.change_24h)}%" for r in rows]
            return self._reply("\n".join(lines) + "\nИсточник: CoinGecko. Данные на момент запроса.")
        if action == "market":
            currency = await self.store.get_currency(user_id)
            g = await self.market.global_overview(currency.lower())
            return self._reply(f"🌐 Рынок · {currency}\nКапитализация: {fmt_number(g.total_market_cap)}\nОбъём 24ч: {fmt_number(g.total_volume_24h)}\nBTC: {fmt_number(g.btc_dominance)}% · ETH: {fmt_number(g.eth_dominance)}%\nАктивных монет: {fmt_number(g.active_cryptocurrencies)}\nИзменение капитализации 24ч (USD): {fmt_number(g.market_cap_change_24h)}%\nИсточник: CoinGecko. Данные на момент запроса.")
        if action in ("coin_bitcoin", "coin_ethereum", "coin_solana"):
            return await self._handle_input(user_id, action.removeprefix("coin_"))
        if action == "coin_manual":
            return self._reply("Введите точный CoinGecko ID.", "popular")
        if action in ("price", "coin", "favorite_add", "favorite_remove", "buy", "sell"):
            self._states[user_id] = Dialog(action + "_coin")
            if argument and action in ("price", "coin"):
                return await self._handle_input(user_id, argument)
            return self._reply("Введите точный CoinGecko ID, например bitcoin или ethereum.", "popular")
        if action in ("days_1", "days_7", "days_30", "days_90"):
            state = self._states.get(user_id)
            if not state or state.step != "coin_period":
                return self._reply("Сначала выберите монету.")
            return await self._analysis(user_id, state.data["coin_id"], int(action.split("_")[1]))
        if action == "portfolio":
            self._states.pop(user_id, None)
            return self._reply("💼 Виртуальный портфель. Учёт сделок ведётся в USD.", "portfolio")
        if action in ("history", "allocation", "pnl"):
            report = await self.portfolio.overview(user_id)
            if action == "history":
                transactions = await self.portfolio.history(user_id)
                lines = [f"{fmt_time(t.occurred_at)} · {t.side} {t.quantity} {t.coin_id} × {t.price} USD · комиссия {t.fee} USD" for t in transactions]
                return self._reply("\n".join(lines) or "История пуста.", "portfolio")
            lines = [f"{p.coin_id}: {p.quantity} · стоимость {fmt_number(p.market_value)} USD · доля {fmt_number(p.allocation_percent)}% · реализовано {p.realized_pnl_usd} USD · нереализовано {fmt_number(p.unrealized_pnl_usd)} USD" for p in report.positions]
            return self._reply(("\n".join(lines) or "Портфель пуст.") + ("\nОценка неполная." if not report.valuation_complete else ""), "portfolio")
        if action in ("favorites", "favorite_list"):
            ids = await self.store.favorites(user_id)
            if not ids:
                return self._reply("Избранное пусто.", "favorites")
            currency = await self.store.get_currency(user_id)
            try:
                prices = {p.coin_id: p.value for p in await self.portfolio.favorite_prices(user_id, currency.lower())}
            except MarketDataError:
                prices = {}
            return self._reply("⭐ Избранное\n" + "\n".join(f"{coin_id}: {fmt_number(prices.get(coin_id))} {currency}" for coin_id in ids) + "\nИсточник: CoinGecko. Данные на момент запроса.", "favorites")
        if action == "settings":
            return self._reply(f"Валюта отображения: {await self.store.get_currency(user_id)}", "settings")
        if action in ("currency_usd", "currency_rub"):
            currency = await self.store.set_currency(user_id, action[-3:].upper())
            return self._reply(f"Валюта отображения: {currency}", "settings")
        if action == "confirm":
            state = self._states.get(user_id)
            if not state or state.step != "trade_confirm" or payload.get("token") != state.token:
                return self._reply("Подтверждение устарело. Начните операцию заново.")
            self._states.pop(user_id, None)
            data = state.data
            try:
                method = self.portfolio.buy if data["side"] == "buy" else self.portfolio.sell
                await method(user_id, data["coin_id"], data["quantity"], data["price"], data["fee"])
            except InsufficientBalanceError:
                return self._reply("Недостаточно монет для продажи.", "portfolio")
            return self._reply("Операция записана в виртуальный портфель.", "portfolio")
        if text.startswith("/"):
            return self._reply("Неизвестная команда. Откройте /help.")
        return await self._handle_input(user_id, text)

    async def _handle_input(self, user_id: int, text: str) -> BotReply:
        state = self._states.get(user_id)
        if state is None:
            return self._reply("Выберите раздел в меню или введите /help.", "menu")
        if state.step.endswith("_coin"):
            if not text or " " in text or (len(text) <= 5 and text.lower() not in POPULAR):
                return self._reply("Введите точный CoinGecko ID. Неоднозначные тикеры не используются.", "popular")
            coin_id = text.lower()
            kind = state.step.removesuffix("_coin")
            if kind == "price":
                currency = await self.store.get_currency(user_id)
                price = (await self.market.prices([coin_id], currency.lower()))[0]
                self._states.pop(user_id, None)
                return self._reply(f"{coin_id}: {fmt_number(price.value)} {currency}\nИсточник: CoinGecko. Данные на момент запроса.")
            if kind == "coin":
                state.step = "coin_period"
                state.data["coin_id"] = coin_id
                return self._reply("Выберите период: 1, 7, 30 или 90 дней.", "periods")
            if kind in ("favorite_add", "favorite_remove"):
                if kind == "favorite_add":
                    await self.market.prices([coin_id], "usd")
                    await self.store.add_favorite(user_id, coin_id)
                else:
                    await self.store.remove_favorite(user_id, coin_id)
                self._states.pop(user_id, None)
                return self._reply("Избранное обновлено.", "favorites")
            await self.market.prices([coin_id], "usd")
            state.step = "trade_quantity"
            state.data = {"coin_id": coin_id, "side": kind}
            return self._reply("Введите количество монет.")
        if state.step in ("trade_quantity", "trade_price", "trade_fee"):
            from crypto_monitor_bot.services.portfolio import _decimal
            try:
                value = _decimal(text, positive=state.step != "trade_fee")
            except ValueError:
                return self._reply("Введите корректное конечное число. Количество и цена должны быть больше нуля, комиссия неотрицательна.")
            key = state.step.removeprefix("trade_")
            state.data[key] = value
            if key == "quantity":
                state.step = "trade_price"
                return self._reply("Введите цену сделки в USD.")
            if key == "price":
                state.step = "trade_fee"
                return self._reply("Введите комиссию в USD (0 допустимо).")
            state.step = "trade_confirm"
            state.token = secrets.token_urlsafe(16)
            data = state.data
            return BotReply(f"Проверьте операцию: {data['side']} {data['quantity']} {data['coin_id']} × {data['price']} USD, комиссия {data['fee']} USD. Подтвердите или отмените.", keyboard("confirm", token=state.token))
        return self._reply("Используйте кнопки выбора периода или вернитесь в меню.")

    async def _analysis(self, user_id: int, coin_id: str, days: int) -> BotReply:
        currency = await self.store.get_currency(user_id)
        data = await self.market.coin_analysis(coin_id, currency.lower(), days)
        self._states.pop(user_id, None)
        return self._reply(f"📈 {data.coin.name} ({data.coin.symbol.upper()}) · {currency}\nЦена: {fmt_number(data.price)}\nКапитализация: {fmt_number(data.market_cap)}\nОбъём 24ч: {fmt_number(data.volume_24h)}\nМакс/мин 24ч: {fmt_number(data.high_24h)} / {fmt_number(data.low_24h)}\nИзменение 24ч: {fmt_number(data.change_24h)}%\n7д: {fmt_number(data.change_7d.value if data.change_7d else None)}% (расчётное)\n30д: {fmt_number(data.change_30d.value if data.change_30d else None)}% (расчётное)\nИстория: {days} дн., {len(data.history)} точек\nОбновлено: {fmt_time(data.last_updated)}\nИсточник: CoinGecko.")
