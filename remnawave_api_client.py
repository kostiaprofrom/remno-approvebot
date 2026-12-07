from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
import aiohttp

logger = logging.getLogger(__name__)

class RemnawaveException(Exception):
    """Базовое исключение для нашего клиента."""
    pass

class RemnawaveAPIError(RemnawaveException):
    """Ошибка, возвращенная самой панелью (код ответа >= 400)."""
    pass


class RemnawaveClient:
    """Enterprise-клиент для интеграции с API панели управления Remnawave."""

    def __init__(
        self,
        base_url: str,
        token: str,
        default_squad_uuid: str | None = None,
        verify_ssl: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.default_squad_uuid = (default_squad_uuid or "").strip() or None
        self.verify_ssl = verify_ssl
        
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            async with self._lock:
                if self._session is None or self._session.closed:
                    timeout = aiohttp.ClientTimeout(total=30)
                    self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    @staticmethod
    def build_username(telegram_id: int, telegram_username: str | None) -> str:
        if telegram_username:
            value = telegram_username.strip().lstrip("@").lower()
            cleaned = [ch if ch.isalnum() or ch in ("_", "-", ".") else "_" for ch in value]
            username = "".join(cleaned).strip("._-")
            if username:
                return username
        return f"tg_{telegram_id}"

    @staticmethod
    def _dt_to_iso(dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _parse_dt(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return None

    @staticmethod
    def _extract_data(payload: Any) -> Any:
        if not isinstance(payload, dict):
            return payload
        if len(payload) == 1:
            for key in ("response", "data", "result", "user"):
                if key in payload:
                    return payload[key]
        return payload

    @staticmethod
    def _extract_user_id(user_obj: Any) -> int | str | None:
        if isinstance(user_obj, dict):
            raw_id = user_obj.get("id")
            if raw_id is not None:
                try:
                    return int(raw_id)
                except (ValueError, TypeError):
                    return str(raw_id)
            # fallback для старых объектов (если вдруг осталось uuid)
            val = user_obj.get("uuid")
            if val is not None:
                return str(val)
        return None

    @staticmethod
    def _extract_user_uuid(user_obj: Any) -> str | None:
        # Теперь это возвращает числовой id как строку
        if isinstance(user_obj, dict):
            val = user_obj.get("id") or user_obj.get("uuid")
            return str(val) if val is not None else None
        return None

    @staticmethod
    def _extract_subscription_url(user_obj: Any) -> str | None:
        if not isinstance(user_obj, dict):
            return None
        for key in ("subscription_url", "subscriptionUrl", "subscription", "url"):
            value = user_obj.get(key)
            if value:
                return str(value)
        return None

    @staticmethod
    def _extract_expire_at(user_obj: Any) -> datetime | None:
        if not isinstance(user_obj, dict):
            return None
        return RemnawaveClient._parse_dt(user_obj.get("expire_at") or user_obj.get("expireAt"))

    def extract_user_uuid(self, user_obj: Any) -> str | None:
        return self._extract_user_uuid(user_obj)

    def extract_subscription_url(self, user_obj: Any) -> str | None:
        return self._extract_subscription_url(user_obj)

    def extract_expire_at_iso(self, user_obj: Any) -> str | None:
        dt = self._extract_expire_at(user_obj)
        return self._dt_to_iso(dt) if dt else None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        logger.debug(f"HTTP Запрос: {method} {url}")

        session = await self.get_session()
        
        try:
            async with session.request(
                method=method,
                url=url,
                headers=self._headers(),
                json=json_data,
                params=params,
                ssl=self.verify_ssl,
            ) as response:
                
                # Новые API возвращают 204/202 без тела
                if response.status in (204, 202):
                    logger.debug(f"HTTP Ответ {response.status} (No Content/Accepted)")
                    return {"_http_status": response.status, "success": True}

                if response.status == 404:
                    logger.debug(f"HTTP Ресурс не найден (404): {url}")
                    return {"_http_status": 404}

                text = await response.text()
                logger.debug(f"HTTP Статус ответа: {response.status} | Тело (300 симв.): {text[:300]}")

                try:
                    parsed = await response.json(content_type=None)
                except Exception:
                    parsed = {"_raw_text": text}

                if response.status >= 400:
                    error_msg = f"HTTP Error {response.status} | URL: {url} | Response: {parsed}"
                    logger.error(error_msg)
                    raise RemnawaveAPIError(error_msg)

                return parsed
        except aiohttp.ClientError as e:
            logger.error(f"Сетевая ошибка при запросе к Remnawave API ({url}): {e}")
            raise RemnawaveException(f"Remnawave API недоступно: {e}")

    async def get_internal_squad_by_uuid(self, squad_uuid: str) -> dict[str, Any] | None:
        response = await self._request("GET", f"/api/internal-squads/{squad_uuid}")
        if isinstance(response, dict) and response.get("_http_status") == 404:
            logger.warning(f"Внутренний сквад с UUID {squad_uuid} не найден на сервере (404).")
            return None
        data = self._extract_data(response)
        return data if isinstance(data, dict) else None

    async def verify_default_internal_squad(self) -> None:
        if not self.default_squad_uuid:
            logger.info("Дефолтный UUID сквада не задан в конфигурации. Проверка пропущена.")
            return
        squad = await self.get_internal_squad_by_uuid(self.default_squad_uuid)
        if squad is None:
            error_msg = f"Критическая ошибка: Дефолтный сквад с UUID {self.default_squad_uuid} не найден в панели!"
            logger.critical(error_msg)
            raise RemnawaveException(error_msg)
        squad_name = squad.get("name") if isinstance(squad, dict) else None
        logger.info(f"Дефолтный сквад проверен: {self.default_squad_uuid} | Имя: {squad_name}")

    # GET /api/users/{userId} (старый путь с {uuid} теперь тоже работает, но мы используем числовой id)
    async def get_user_by_uuid(self, user_uuid: str) -> dict[str, Any] | None:
        response = await self._request("GET", f"/api/users/{user_uuid}")
        if isinstance(response, dict) and response.get("_http_status") == 404:
            return None
        data = self._extract_data(response)
        return data if isinstance(data, dict) else None

    # Новый способ поиска по Telegram ID через /api/users/stream
    async def get_user_by_telegram_id(self, telegram_id: int) -> dict[str, Any] | None:
        response = await self._request(
            "GET",
            "/api/users/stream",
            params={"telegramId": telegram_id}
        )
        if isinstance(response, dict) and response.get("_http_status") == 404:
            return None

        # /api/users/stream возвращает { "data": [...], "nextCursor": ... }
        users = response.get("data") if isinstance(response, dict) else None
        if users is None:
            users = self._extract_data(response)

        if isinstance(users, list) and users:
            return users[0]
        return None

    # Поиск по username (сохранённый эндпоинт)
    async def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        response = await self._request("GET", f"/api/users/by-username/{username}")
        if isinstance(response, dict) and response.get("_http_status") == 404:
            return None
        data = self._extract_data(response)
        return data if isinstance(data, dict) else None

    async def find_user(
        self,
        telegram_id: int,
        telegram_username: str | None = None,
        current_user_uuid: str | None = None,
    ) -> dict[str, Any] | None:
        # 1️⃣ Сначала поиск по Telegram ID (новый эндпоинт /stream)
        try:
            user = await self.get_user_by_telegram_id(telegram_id)
            if user:
                return user
        except Exception as e:
            logger.warning(f"Ошибка поиска по TG ID {telegram_id}: {e}")

        # 2️⃣ Потом поиск по сохранённому числовому ID (если есть)
        if current_user_uuid:
            try:
                user = await self.get_user_by_uuid(current_user_uuid)
                if user:
                    return user
            except Exception as e:
                logger.warning(f"Ошибка поиска по ID {current_user_uuid}: {e}")

        # 3️⃣ И в самом конце – fallback по username
        remnawave_username = self.build_username(telegram_id, telegram_username)
        try:
            user = await self.get_user_by_username(remnawave_username)
            if user:
                return user
        except Exception as e:
            logger.warning(f"Ошибка поиска по никнейму {remnawave_username}: {e}")

        return None

    # Создание пользователя (теперь не передаём uuid)
    async def create_user(self, telegram_id: int, telegram_username: str | None, days: int) -> dict[str, Any]:
        logger.info(f"Создание пользователя для TG ID: {telegram_id}")
        await self.verify_default_internal_squad()

        expire_at = datetime.now(timezone.utc) + timedelta(days=days)
        remnawave_username = self.build_username(telegram_id, telegram_username)

        payload = {
            "username": remnawave_username,
            "status": "ACTIVE",
            "expireAt": self._dt_to_iso(expire_at),
            "trafficLimitBytes": 0,
            "trafficLimitStrategy": "NO_RESET",
            "telegramId": telegram_id,
            "description": "Created by Telegram bot",
            "tag": "TELEGRAM_BOT",
            "activeInternalSquads": [self.default_squad_uuid] if self.default_squad_uuid else [],
        }

        response = await self._request(method="POST", path="/api/users", json_data=payload)
        created_user = self._extract_data(response)

        if not isinstance(created_user, dict):
            raise RemnawaveException(f"Некорректный формат ответа создания пользователя: {created_user}")

        # В ответе теперь приходит числовой id, сохраняем как строку
        user_id = self._extract_user_uuid(created_user)  # будет строкой
        return {
            "success": True,
            "action": "created_and_extended",
            "user_uuid": user_id,          # для обратной совместимости
            "subscription_url": self._extract_subscription_url(created_user),
            "expires_at": self._dt_to_iso(expire_at),
            "raw": created_user,
        }

    # Обновление через PATCH /api/users (пока работает, но можно заменить на extend)
    async def update_user_expire_at(self, user: dict[str, Any], days: int) -> dict[str, Any]:
        user_id = self._extract_user_id(user)
        username = user.get("username")
        
        if user_id is None and not username:
            raise RemnawaveException("У объекта пользователя отсутствует и ID, и Username.")

        current_expire_at = self._extract_expire_at(user)
        now = datetime.now(timezone.utc)

        base_dt = now if (current_expire_at is None or current_expire_at < now) else current_expire_at
        new_expire_at = base_dt + timedelta(days=days)

        payload: dict[str, Any] = {
            "expireAt": self._dt_to_iso(new_expire_at),
        }
        
        # Передаём числовой id в теле
        if user_id is not None:
            payload["id"] = user_id
            
        if username:
            payload["username"] = username

        response = await self._request(method="PATCH", path="/api/users", json_data=payload)
        updated_user = self._extract_data(response)

        if not isinstance(updated_user, dict):
            updated_user = dict(user)
            updated_user["expire_at"] = self._dt_to_iso(new_expire_at)

        if "expire_at" not in updated_user and "expireAt" not in updated_user:
            updated_user["expire_at"] = self._dt_to_iso(new_expire_at)

        return {
            "success": True,
            "action": "extended",
            "user_uuid": str(self._extract_user_id(updated_user) or user_id or ""),
            "subscription_url": self._extract_subscription_url(updated_user) or self._extract_subscription_url(user),
            "expires_at": self._dt_to_iso(new_expire_at),
            "raw": updated_user,
        }

    # Новый метод с использованием POST /api/users/{userId}/actions/extend (рекомендуется)
    async def extend_user(self, user_id: int, days: int) -> dict[str, Any]:
        """
        Продлевает подписку пользователя через новый эндпоинт.
        Возвращает обновлённого пользователя или информацию об успехе.
        """
        response = await self._request(
            "POST",
            f"/api/users/{user_id}/actions/extend",
            json_data={"days": days}
        )
        # Ответ может быть 200 с обновлённым пользователем или 202
        if isinstance(response, dict):
            if response.get("_http_status") in (202, 204):
                # Если нет тела, получаем обновлённого пользователя
                updated = await self.get_user_by_uuid(str(user_id))
                if updated:
                    return {
                        "success": True,
                        "action": "extended",
                        "user_uuid": str(user_id),
                        "subscription_url": self._extract_subscription_url(updated),
                        "expires_at": self.extract_expire_at_iso(updated),
                        "raw": updated,
                    }
                return {"success": True, "action": "extended", "user_uuid": str(user_id)}
            # Иначе извлекаем данные
            data = self._extract_data(response)
            return {
                "success": True,
                "action": "extended",
                "user_uuid": str(self._extract_user_id(data) or user_id),
                "subscription_url": self._extract_subscription_url(data),
                "expires_at": self.extract_expire_at_iso(data),
                "raw": data,
            }
        return {"success": True, "action": "extended", "user_uuid": str(user_id)}

    # Основной метод для создания или продления
    async def ensure_user_and_extend(
        self,
        telegram_id: int,
        telegram_username: str | None,
        days: int,
        current_user_uuid: str | None = None,
    ) -> dict[str, Any]:
        user = await self.find_user(
            telegram_id=telegram_id,
            telegram_username=telegram_username,
            current_user_uuid=current_user_uuid,
        )
        if user is None:
            return await self.create_user(telegram_id=telegram_id, telegram_username=telegram_username, days=days)
        # Можно использовать новый эндпоинт extend_user
        user_id = self._extract_user_id(user)
        if user_id is not None:
            try:
                return await self.extend_user(int(user_id), days)
            except Exception as e:
                logger.warning(f"Ошибка при использовании extend-эндпоинта, падаем на PATCH: {e}")
        # Fallback на старый PATCH
        return await self.update_user_expire_at(user=user, days=days)
