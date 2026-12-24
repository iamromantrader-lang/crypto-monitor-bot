"""Token-independent VK conversation controller."""

import asyncio
import secrets
import time
from collections import deque
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from crypto_monitor_bot.clients.coingecko import CoinGeckoError, CoinGeckoRateLimitError
from crypto_monitor_bot.services.market import MarketDataError, UnknownCoinError, MarketService
from crypto_monitor_bot.storage.repositories import InsufficientBalanceError
from .keyboards import keyboard
from .formatting import fmt_number, fmt_time, fmt_change

POPULAR = {"bitcoin", "ethereum", "solana", "toncoin"}
SIDE_LABELS = {"buy": "Покупка", "sell": "Продажа"}
CONDITION_LABELS = {"ABOVE_OR_EQUAL": "выше или равна", "BELOW_OR_EQUAL": "ниже или равна"}
MAX_INPUT_LENGTH = 256
MAX_NUMBER_LENGTH = 80
USER_REQUEST_LIMIT = 30
USER_REQUEST_WINDOW = 60.0
ALLOWED_ACTIONS = {"menu", "cancel", "back", "help", "alerts", "alert_create", "alert_active", "alert_history", "alert_cancel", "alert_usd", "alert_rub", "alert_above", "alert_below", "top", "market", "coin_bitcoin", "coin_ethereum", "coin_solana", "coin_manual", "price", "coin", "favorite_add", "favorite_remove", "buy", "sell", "days_1", "days_7", "days_30", "days_90", "portfolio", "history", "allocation", "pnl", "favorites", "favorite_list", "settings", "currency_usd", "currency_rub", "confirm"}

COMMANDS = {"/start": "menu", "/menu": "menu", "/price": "price", "/top": "top",
            "/market": "market", "/coin": "coin", "/portfolio": "portfolio",
            "/favorites": "favorites", "/alerts": "alerts", "/settings": "settings", "/help": "help", "/cancel": "cancel"}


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
    def __init__(self, market, portfolio, store, alerts=None):
        self.market, self.portfolio, self.store = market, portfolio, store
        self.alerts = alerts
        self._states: dict[int, Dialog] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._seen: set[tuple[int, str]] = set()
        self._seen_order: deque[tuple[int, str]] = deque()
        self._requests: dict[int, deque[float]] = {}

    async def _market_call(self, method: str, *args):
        call = getattr(self.market, method)
        return await call(*args, allow_stale=True) if isinstance(self.market, MarketService) else await call(*args)

    @staticmethod
    def _freshness(value) -> str:
        if getattr(value, "stale", False):
            stamp = getattr(value, "fetched_at", None)
            age = int(getattr(value, "age_seconds", 0) / 60)
            return f"\n⚠️ Устаревшие данные. Получены: {fmt_time(stamp)}; возраст около {age} мин."
        return ""

    def _reply(self, text: str, section: str = "navigation") -> BotReply:
        return BotReply(text, keyboard(section))

    async def handle(self, user_id: int, text: str = "", payload: dict | None = None,
                     event_id: str | None = None, is_private: bool = True) -> BotReply:
        if not is_private:
            return BotReply("Бот работает только в личных сообщениях сообщества.")
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            return BotReply("")
        if not isinstance(text, str) or len(text) > MAX_INPUT_LENGTH:
            return self._reply("Сообщение слишком длинное.")
        if payload is not None and (not isinstance(payload, dict) or set(payload) - {"action", "token"}
                                    or payload.get("action") not in ALLOWED_ACTIONS
                                    or ("token" in payload and (not isinstance(payload["token"], str)
                                                               or len(payload["token"]) > 64))):
            return self._reply("Кнопка недействительна. Откройте главное меню.", "menu")
        async with self._locks.setdefault(user_id, asyncio.Lock()):
            now = time.monotonic()
            requests = self._requests.setdefault(user_id, deque())
            while requests and now - requests[0] >= USER_REQUEST_WINDOW:
                requests.popleft()
            if len(requests) >= USER_REQUEST_LIMIT:
                return self._reply("Слишком много запросов. Попробуйте через минуту.")
            requests.append(now)
            if event_id and (user_id, event_id) in self._seen:
                return BotReply("")
            if event_id:
                entry = (user_id, event_id)
                self._seen.add(entry)
                self._seen_order.append(entry)
                if len(self._seen_order) > 10_000:
                    self._seen.discard(self._seen_order.popleft())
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
            return self._reply("Помощь. Команды: /price, /top, /market, /coin, /portfolio, /favorites, /alerts, /settings, /help, /cancel. Для монет используйте точный CoinGecko ID.", "menu")
        if action == "alerts":
            self._states.pop(user_id, None)
            if self.alerts is None:
                return self._reply("Ценовые уведомления будут доступны позднее.", "menu")
            return self._reply("🔔 Ценовые уведомления. Выберите действие.", "alerts")
        if action == "alert_create":
            if self.alerts is None:
                return self._reply("Ценовые уведомления будут доступны позднее.")
            self._states[user_id] = Dialog("alert_coin")
            return self._reply("Введите точный CoinGecko ID для уведомления.", "popular")
        if action == "alert_active":
            rows = await self.alerts.active(user_id)
            lines = [f"#{a.id} · {a.coin_id} · цена {CONDITION_LABELS[a.condition]} {fmt_number(a.target_price, currency=a.currency)}" for a in rows]
            return self._reply("Активные уведомления:\n" + ("\n".join(lines) or "Нет активных уведомлений."), "alerts")
        if action == "alert_history":
            rows = await self.alerts.history(user_id)
            lines = [f"#{a.id} · {a.coin_id} · {fmt_number(a.trigger_price, currency=a.currency)} · {fmt_time(a.triggered_at)}" for a in rows]
            return self._reply("История срабатываний:\n" + ("\n".join(lines) or "История пуста."), "alerts")
        if action == "alert_cancel":
            self._states[user_id] = Dialog("alert_cancel_id")
            return self._reply("Введите номер уведомления для отмены.", "alerts")
        if action in ("alert_usd", "alert_rub"):
            state = self._states.get(user_id)
            if not state or state.step != "alert_currency":
                return self._reply("Выбор валюты устарел.", "alerts")
            state.data["currency"] = action[-3:].upper()
            state.step = "alert_condition"
            return self._reply("Выберите условие достижения цены.", "alert_condition")
        if action in ("alert_above", "alert_below"):
            state = self._states.get(user_id)
            if not state or state.step != "alert_condition":
                return self._reply("Выбор условия устарел.", "alerts")
            state.data["condition"] = "ABOVE_OR_EQUAL" if action == "alert_above" else "BELOW_OR_EQUAL"
            state.step = "alert_target"
            return self._reply("Введите целевую цену в выбранной валюте.")
        if action == "top":
            currency = await self.store.get_currency(user_id)
            rows = await self._market_call("top10", currency.lower())
            lines = [f"{r.rank or '?'}. {r.name} ({r.symbol.upper()})\n"
                     f"Цена: {fmt_number(r.price, currency=currency)} · 24 ч: {fmt_change(r.change_24h)}\n"
                     f"Капитализация: {fmt_number(r.market_cap, currency=currency)}\n"
                     f"Объём 24 ч: {fmt_number(r.volume_24h, currency=currency)}" for r in rows]
            return self._reply("🏆 Топ-10 монет\n\n" + "\n\n".join(lines) + "\n\nИсточник: CoinGecko." + (self._freshness(rows[0]) if rows else ""))
        if action == "market":
            currency = await self.store.get_currency(user_id)
            g = await self._market_call("global_overview", currency.lower())
            return self._reply(f"🌐 Рынок · {currency}\nКапитализация: {fmt_number(g.total_market_cap, currency=currency)}\nОбъём 24 ч: {fmt_number(g.total_volume_24h, currency=currency)}\nBTC: {fmt_change(g.btc_dominance)} · ETH: {fmt_change(g.eth_dominance)}\nАктивных монет: {fmt_number(g.active_cryptocurrencies)}\nИзменение капитализации за 24 ч: {fmt_change(g.market_cap_change_24h)}\nИсточник: CoinGecko." + self._freshness(g))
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
            if action == "history":
                transactions = await self.portfolio.history(user_id)
                lines = [f"{fmt_time(t.occurred_at)} · {SIDE_LABELS[t.side]} · {t.coin_id}\n"
                         f"Количество: {fmt_number(t.quantity)} · Цена: {fmt_number(t.price, currency='USD')}\n"
                         f"Комиссия: {fmt_number(t.fee, currency='USD')}" for t in transactions]
                return self._reply("📜 История операций\n\n" + ("\n\n".join(lines) or "История пуста."), "portfolio")
            report = await self.portfolio.overview(user_id)
            note = ("\nОценка неполная." if not report.valuation_complete else "") + (
                f"\n⚠️ Оценка по устаревшим ценам, возраст около {int(report.valuation_age_seconds / 60)} мин."
                if report.valuation_stale else "")
            if action == "allocation":
                lines = [f"{p.coin_id} · {fmt_number(p.quantity)} монет\n"
                         f"Стоимость: {fmt_number(p.market_value, currency='USD')} · Доля: {fmt_change(p.allocation_percent)}"
                         for p in report.positions if p.quantity > 0]
                return self._reply("📊 Структура портфеля\n\n" + ("\n\n".join(lines) or "Нет открытых позиций.") + note, "portfolio")
            lines = [f"{p.coin_id}\nРеализовано: {fmt_number(p.realized_pnl_usd, currency='USD')}\n"
                     f"Нереализовано: {fmt_number(p.unrealized_pnl_usd, currency='USD')} · Доходность: {fmt_change(p.unrealized_return_percent)}"
                     for p in report.positions]
            return self._reply("💵 Прибыль и убыток\n\n" + ("\n\n".join(lines) or "Портфель пуст.") +
                               f"\n\nВсего реализовано: {fmt_number(report.realized_pnl_usd, currency='USD')}" + note, "portfolio")
        if action in ("favorites", "favorite_list"):
            ids = await self.store.favorites(user_id)
            if not ids:
                return self._reply("Избранное пусто.", "favorites")
            currency = await self.store.get_currency(user_id)
            try:
                quotes = await self.portfolio.favorite_prices(user_id, currency.lower())
                prices = {p.coin_id: p for p in quotes}
            except MarketDataError:
                prices = {}
            return self._reply("⭐ Избранное\n" + "\n".join(f"{coin_id}: {fmt_number(prices[coin_id].value, currency=currency) if coin_id in prices else 'недоступно'}" for coin_id in ids) + "\nИсточник: CoinGecko." + ("\n⚠️ Часть цен устарела. " + "; ".join(f"{p.coin_id}: {fmt_time(p.fetched_at)}, возраст {int(p.age_seconds / 60)} мин." for p in prices.values() if getattr(p, "stale", False)) if any(getattr(p, "stale", False) for p in prices.values()) else ""), "favorites")
        if action == "settings":
            return self._reply(f"Валюта отображения: {await self.store.get_currency(user_id)}", "settings")
        if action in ("currency_usd", "currency_rub"):
            currency = await self.store.set_currency(user_id, action[-3:].upper())
            return self._reply(f"Валюта отображения: {currency}", "settings")
        if action == "confirm":
            state = self._states.get(user_id)
            if state and state.step == "alert_confirm":
                if payload.get("token") != state.token:
                    return self._reply("Подтверждение устарело. Создайте уведомление заново.", "alerts")
                self._states.pop(user_id, None)
                data = state.data
                alert, met = await self.alerts.create(user_id, data["coin_id"], data["target"],
                                                      data["currency"], data["condition"])
                message = f"Уведомление #{alert.id} создано."
                if met:
                    message += " Условие уже выполнено, уведомление может сработать при ближайшей проверке."
                return self._reply(message, "alerts")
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
            if kind == "alert":
                await self.market.prices([coin_id], "usd")
                state.data["coin_id"] = coin_id
                state.step = "alert_currency"
                return self._reply("Выберите валюту порога: USD или RUB.", "alert_currency")
            if kind == "price":
                currency = await self.store.get_currency(user_id)
                price = (await self._market_call("prices", [coin_id], currency.lower()))[0]
                self._states.pop(user_id, None)
                return self._reply(f"{coin_id}: {fmt_number(price.value, currency=currency)}\nИсточник: CoinGecko.{self._freshness(price)}")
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
        if state.step == "alert_cancel_id":
            try:
                alert_id = int(text)
                if alert_id <= 0:
                    raise ValueError
            except ValueError:
                return self._reply("Введите положительный номер уведомления.")
            removed = await self.alerts.cancel(user_id, alert_id)
            self._states.pop(user_id, None)
            return self._reply("Уведомление отменено." if removed else "Активное уведомление не найдено.", "alerts")
        if state.step == "alert_target":
            if len(text) > MAX_NUMBER_LENGTH:
                return self._reply("Число слишком длинное.")
            try:
                target = Decimal(text)
                if not target.is_finite() or target <= 0:
                    raise ValueError
            except (InvalidOperation, ValueError):
                return self._reply("Введите конечную целевую цену больше нуля.")
            state.data["target"] = target
            state.step = "alert_confirm"
            state.token = secrets.token_urlsafe(16)
            data = state.data
            operator = "≥" if data["condition"] == "ABOVE_OR_EQUAL" else "≤"
            return BotReply(f"Проверьте уведомление: {data['coin_id']} {operator} {fmt_number(target, currency=data['currency'])}. Подтвердите или отмените.", keyboard("confirm", token=state.token))
        if state.step in ("trade_quantity", "trade_price", "trade_fee"):
            if len(text) > MAX_NUMBER_LENGTH:
                return self._reply("Число слишком длинное.")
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
            return BotReply(f"Проверьте операцию: {SIDE_LABELS[data['side']]} · {fmt_number(data['quantity'])} {data['coin_id']} × {fmt_number(data['price'], currency='USD')} · комиссия {fmt_number(data['fee'], currency='USD')}. Подтвердите или отмените.", keyboard("confirm", token=state.token))
        return self._reply("Используйте кнопки выбора периода или вернитесь в меню.")

    async def _analysis(self, user_id: int, coin_id: str, days: int) -> BotReply:
        currency = await self.store.get_currency(user_id)
        data = await self._market_call("coin_analysis", coin_id, currency.lower(), days)
        self._states.pop(user_id, None)
        return self._reply(f"📈 {data.coin.name} ({data.coin.symbol.upper()}) · {currency}\nЦена: {fmt_number(data.price, currency=currency)}\nКапитализация: {fmt_number(data.market_cap, currency=currency)}\nОбъём 24 ч: {fmt_number(data.volume_24h, currency=currency)}\nМакс/мин 24 ч: {fmt_number(data.high_24h, currency=currency)} / {fmt_number(data.low_24h, currency=currency)}\nИзменение 24 ч: {fmt_change(data.change_24h)}\n7 дн.: {fmt_change(data.change_7d.value if data.change_7d else None, calculated=bool(data.change_7d and data.change_7d.calculated))}\n30 дн.: {fmt_change(data.change_30d.value if data.change_30d else None, calculated=bool(data.change_30d and data.change_30d.calculated))}\nИстория: {days} дн., {len(data.history)} точек\nОбновлено: {fmt_time(data.last_updated)}\nИсточник: CoinGecko.{self._freshness(data)}")
