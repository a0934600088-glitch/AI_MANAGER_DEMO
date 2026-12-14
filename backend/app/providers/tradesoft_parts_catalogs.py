"""TradeSoft OEM Parts.Catalogs API adapter.

Uses the documented REST API. Authorization is the raw API key (no Bearer prefix).
Credentials are only read from server environment variables.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import urljoin, urlparse
from typing import Any, Literal

import httpx

BASE_URL = "https://api.parts-catalogs.com/v1"
logger = logging.getLogger(__name__)


class TradesoftError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class TradesoftPartsCatalogsAdapter:
    """Client for VIN decode, catalogue schemas and OEM part diagrams."""

    def __init__(self, token: str, timeout_seconds: float = 25.0):
        if not token or not token.strip():
            raise ValueError("TradeSoft API token is required")
        if timeout_seconds <= 0:
            raise ValueError("TradeSoft timeout must be positive")
        self._token = token.strip()
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        # VIN catalogue hierarchy is shared by all part-name searches for this vehicle.
        self._catalog_paths_cache: dict[str, tuple[float, dict[str, list[list[str]]]]] = {}
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get(self, path: str, params: dict[str, Any] | None = None, lang: str = "en") -> Any:
        headers = {
            "Authorization": self._token,
            "Accept": "application/json",
            "Accept-Language": lang if lang in {"en", "ru", "uk"} else "en",
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(BASE_URL + path, params=params or {}, headers=headers)
        except httpx.TimeoutException:
            raise TradesoftError("timeout", "TradeSoft API request timed out.") from None
        except httpx.RequestError:
            raise TradesoftError("unavailable", "TradeSoft API is unreachable.") from None

        if response.status_code == 401:
            raise TradesoftError("authorization_error", "TradeSoft rejected the API key (HTTP 401).", 401)
        if response.status_code == 403:
            request_id = response.headers.get("x-request-id") or response.headers.get("X-Request-ID")
            logger.warning("TradeSoft access denied: path=%s request_id=%s", path, request_id or "not-provided")
            raise TradesoftError(
                "access_denied",
                f"TradeSoft denied access to endpoint {path} (HTTP 403). Request ID: {request_id or 'not-provided'}.",
                403,
            )
        if response.status_code == 404:
            raise TradesoftError("not_found", "TradeSoft found no matching catalogue data (HTTP 404).", 404)
        if response.status_code == 429:
            raise TradesoftError("rate_limited", "TradeSoft API rate limit reached (HTTP 429).", 429)
        if response.status_code >= 500:
            raise TradesoftError("unavailable", f"TradeSoft API server error (HTTP {response.status_code}).", response.status_code)
        if response.status_code >= 400:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text
            detail_text = str(detail)[:350]
            detail_text = re.sub(r"[A-HJ-NPR-Z0-9]{17}", lambda match: "*" * 13 + match.group(0)[-4:], detail_text, flags=re.IGNORECASE)
            request_id = response.headers.get("x-request-id") or response.headers.get("X-Request-ID")
            suffix = f" Request ID: {request_id}." if request_id else ""
            raise TradesoftError(
                "upstream_error",
                f"TradeSoft API rejected the request (HTTP {response.status_code}): {detail_text}.{suffix}",
                response.status_code,
            )
        try:
            return response.json()
        except ValueError:
            raise TradesoftError("invalid_response", "TradeSoft returned a non-JSON response.", response.status_code) from None

    @staticmethod
    def _rows(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, dict):
            keys = {
                re.sub(r"[^a-z0-9]", "", str(key).lower()): value
                for key, value in payload.items()
            }
            # TradeSoft has returned both camelCase and uppercase-ID variants.
            if any(key in keys for key in ("catalogid", "catalogueid", "carid", "vehicleid")):
                return [payload]
            if any(key in keys for key in ("title", "brand", "manufacturer", "model")):
                return [payload]
            for key in ("data", "items", "results", "cars", "list", "groups", "vehicle", "car"):
                value = payload.get(key)
                if isinstance(value, (dict, list)):
                    rows = TradesoftPartsCatalogsAdapter._rows(value)
                    if rows:
                        return rows
        return []
    async def decode(self, identifier: str, kind: Literal["vin", "frame"] = "vin", lang: str = "en") -> list[dict[str, Any]]:
        value = identifier.strip().upper()
        pattern = r"[A-HJ-NPR-Z0-9]{17}" if kind == "vin" else r"[A-Z0-9]{5,40}"
        if not re.fullmatch(pattern, value):
            raise TradesoftError("invalid_identifier", "Vehicle identifier format is invalid.")

        cache_key = f"{kind}:{value}"
        async with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > time.monotonic():
                return cached[1]

        payload = await self._get("/car/info", {"q": value}, lang)
        rows = self._rows(payload)
        if not rows:
            raise TradesoftError("not_found", "TradeSoft returned no vehicle match.")

        candidates: list[dict[str, Any]] = []
        for row in rows:
            # Keep the provider's original fields and identifiers intact: catalogId,
            # carId and criteria are required by every subsequent catalogue call.
            item = dict(row)
            item["provider"] = "tradesoft_parts_catalogs"
            item["identifier"] = value
            item["identifier_type"] = kind
            if kind == "vin":
                item["vin"] = value
            else:
                item["frame"] = value
            candidates.append(item)

        # CarInfo supplies the vehicle identity. TradeSoft documents Car2 as the
        # detailed selected-vehicle record (including its parameter collection).
        # Enrich only an unambiguous result; never guess which variant to expand.
        if len(candidates) == 1:
            vehicle = candidates[0]
            def provider_value(record: dict[str, Any], *names: str) -> Any:
                wanted = {re.sub(r"[^a-z0-9]", "", name.lower()) for name in names}
                for key, value in record.items():
                    normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
                    if normalized_key in wanted and value not in (None, ""):
                        return value
                return None

            catalog_id = provider_value(vehicle, "catalogId", "catalogID", "catalog_id", "catalogueId", "catalogue_id")
            car_id = provider_value(vehicle, "carId", "carID", "car_id", "vehicleId", "vehicle_id")
            criteria = provider_value(vehicle, "criteria", "carCriteria", "car_criteria")
            if catalog_id is not None:
                vehicle.setdefault("catalogId", catalog_id)
            if car_id is not None:
                vehicle.setdefault("carId", car_id)
            if criteria is not None:
                vehicle.setdefault("criteria", criteria)
            if catalog_id is not None and car_id is not None:
                detail_params: dict[str, Any] = {}
                if criteria not in (None, ""):
                    detail_params["criteria"] = criteria
            else:
                vehicle["vehicle_details_status"] = "not_requested"
                vehicle["vehicle_details_error"] = "missing_catalog_identity"
                try:
                    details = await self._get(
                        f"/catalogs/{catalog_id}/cars2/{car_id}",
                        detail_params,
                        lang,
                    )
                    if isinstance(details, dict) and isinstance(details.get("data"), dict):
                        details = details["data"]
                    elif isinstance(details, dict) and isinstance(details.get("data"), list):
                        detail_rows = [row for row in details["data"] if isinstance(row, dict)]
                        details = detail_rows[0] if len(detail_rows) == 1 else details
                    if isinstance(details, dict):
                        for key, detail_value in details.items():
                            if detail_value in (None, ""):
                                continue
                            if key == "parameters" and isinstance(detail_value, list):
                                original = vehicle.get("parameters")
                                if isinstance(original, list):
                                    vehicle["parameters"] = original + detail_value
                                else:
                                    vehicle["parameters"] = detail_value
                            elif key not in {"catalogId", "carId", "criteria"}:
                                if vehicle.get(key) in (None, "", [], {}):
                                    vehicle[key] = detail_value
                                elif key not in vehicle:
                                    vehicle[key] = detail_value
                        vehicle["vehicle_details_status"] = "success"
                    else:
                        vehicle["vehicle_details_status"] = "empty"
                except TradesoftError as exc:
                    # The base VIN identity remains valid; detailed enrichment is
                    # explicitly marked unavailable and does not fabricate fields.
                    vehicle["vehicle_details_status"] = "unavailable"
                    vehicle["vehicle_details_error"] = exc.code

        async with self._lock:
            self._cache[cache_key] = (time.monotonic() + 86400, candidates)
        return candidates

    @staticmethod
    def _truthy(value: Any) -> bool:
        return value is True or value == 1 or str(value).strip().lower() in {"true", "1", "yes"}

    @staticmethod
    def _schema_group_id(row: dict[str, Any]) -> Any:
        for key in ("groupId", "group_id", "groupID", "id", "Id"):
            value = row.get(key)
            if value not in (None, ""):
                return value
        return None

    @staticmethod
    def _image_key(value: Any) -> str:
        image = str(value or "").strip().split("?", 1)[0]
        if image.startswith("https://"):
            image = image[8:]
        elif image.startswith("http://"):
            image = image[7:]
        elif image.startswith("//"):
            image = image[2:]
        # TradeSoft schemas may return a resized thumbnail URL (/r/300x430/),
        # while groups2/parts2 return the same original diagram without that
        # derivative prefix. Compare the underlying asset identity, not size.
        image = re.sub(r"/r/\d+x\d+/", "/", image, count=1, flags=re.IGNORECASE)
        return image.rstrip("/")

    @classmethod
    def _parts_payload_complete(cls, payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        groups = payload.get("partGroups") or payload.get("part_groups") or []
        if not isinstance(groups, list):
            return False
        parts = payload.get("parts") if isinstance(payload.get("parts"), list) else []
        if not parts:
            parts = [
                part
                for group in groups if isinstance(group, dict)
                for part in (group.get("parts") or [])
                if isinstance(part, dict)
            ]
        positions = payload.get("positions") or []
        return bool(payload.get("img") and parts and isinstance(positions, list) and positions)

    async def _search_schemas(
        self, catalog_id: Any, car_id: Any, query: str, lang: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
        # The browser's terminology engine sends alternatives separated by "|".
        # Search every phrase independently; TradeSoft q is not a multi-term expression.
        terms = list(dict.fromkeys(term.strip() for term in query.split("|") if term.strip()))
        if not terms:
            terms = [query.strip()]

        suggestions_by_id: dict[str, dict[str, Any]] = {}
        schemas_by_id: dict[str, dict[str, Any]] = {}
        first_payload: Any = None
        for term in terms:
            try:
                suggestions_payload = await self._get(
                    f"/catalogs/{catalog_id}/groups-suggest", {"q": term}, lang
                )
            except TradesoftError as exc:
                if exc.code != "not_found":
                    raise
                # One unsupported synonym must not abort other valid search terms.
                suggestions_payload = []
            term_ids: list[str] = []
            for suggestion in self._rows(suggestions_payload):
                sid = suggestion.get("sid", suggestion.get("id"))
                if sid is None or not str(sid).strip():
                    continue
                sid_text = str(sid).strip()
                term_ids.append(sid_text)
                suggestions_by_id.setdefault(sid_text, {
                    "sid": sid_text,
                    "name": str(suggestion.get("name") or suggestion.get("title") or term),
                })

            schema_params: dict[str, Any] = {"carId": car_id, "partName": term}
            if term_ids:
                schema_params["partNameIds"] = ",".join(dict.fromkeys(term_ids))
            try:
                schema_payload = await self._get(
                    f"/catalogs/{catalog_id}/schemas", schema_params, lang
                )
            except TradesoftError as exc:
                if exc.code != "not_found":
                    raise
                # Continue with the remaining terminology variants when a single
                # provider query has no matching schema.
                continue
            if first_payload is None:
                first_payload = schema_payload
            for schema in self._rows(schema_payload):
                schema_id = self._schema_group_id(schema)
                dedupe_key = str(schema_id) if schema_id is not None else (
                    self._image_key(schema.get("img")) + "|" + str(schema.get("name") or "")
                )
                schemas_by_id.setdefault(dedupe_key, schema)

        rows = list(schemas_by_id.values())
        if isinstance(first_payload, dict):
            envelope = dict(first_payload)
            list_key = next(
                (key for key in ("list", "data", "items", "results", "schemas")
                 if isinstance(envelope.get(key), list)),
                "list",
            )
            envelope[list_key] = rows
        else:
            envelope = {"list": rows}
        return list(suggestions_by_id.values()), envelope, rows

    @staticmethod
    def _schema_label(schema: dict[str, Any], paths: list[list[str]] | None = None) -> str:
        """Collect only provider-authored labels used for conservative classification."""
        names: list[str] = []
        for key in ("name", "title", "description", "partName", "part_name", "text"):
            value = schema.get(key)
            if value not in (None, ""):
                names.append(str(value))
        for item in schema.get("partNames", []) if isinstance(schema.get("partNames"), list) else []:
            if isinstance(item, dict):
                value = item.get("name") or item.get("title")
                if value:
                    names.append(str(value))
        for path in paths or []:
            names.extend(str(part) for part in path if part)
        return " ".join(names).lower()

    @classmethod
    def _schema_brake_category(
        cls, schema: dict[str, Any], paths: list[list[str]] | None = None
    ) -> tuple[str, str] | None:
        """Classify a brake diagram only from explicit VIN-catalogue labels."""
        label = cls._schema_label(schema, paths)
        parking = bool(re.search(
            r"parking[- ]?brake|hand[- ]?brake|handbrake|park brake|стояночн|ручник|"
            r"parking brake shoe|brake shoe.{0,24}(?:parking|hand)",
            label,
        ))
        if parking:
            return ("parking_brake", "Колодки стояночного тормоза (ручника)")
        drum = bool(re.search(r"\bdrum\b|барабан|барабанн|барабанні", label))
        if drum:
            return ("drum_brake", "Барабанная тормозная система")
        is_brake = bool(re.search(
            r"brak|disc|rotor|pad|lining|тормоз|колод|диск|гальм|накладк",
            label,
        ))
        if not is_brake:
            return None
        axle = cls._schema_axle(schema, paths)
        if axle == "front":
            return ("front_brake", "Передняя тормозная система")
        if axle == "rear":
            return ("rear_brake", "Задняя тормозная система")
        return None

    @staticmethod
    def _schema_axle(schema: dict[str, Any], paths: list[list[str]] | None = None) -> str | None:
        """Return an axle only when the provider's own labels identify it."""
        names: list[str] = []
        for key in ("name", "title", "description", "partName", "part_name", "text"):
            value = schema.get(key)
            if value not in (None, ""):
                names.append(str(value))
        for item in schema.get("partNames", []) if isinstance(schema.get("partNames"), list) else []:
            if isinstance(item, dict):
                value = item.get("name") or item.get("title")
                if value:
                    names.append(str(value))
        for path in paths or []:
            names.extend(str(part) for part in path if part)
        label = " ".join(names).lower()
        front = bool(re.search(r"\bfront\b|front[- ]?(?:axle|wheel|brake)|передн", label))
        rear = bool(re.search(r"\brear\b|\bback\b|rear[- ]?(?:axle|wheel|brake)|задн", label))
        if front == rear:
            return None
        return "front" if front else "rear"

    async def _schema_catalog_paths(
        self,
        catalog_id: Any,
        base_params: dict[str, Any],
        schemas: list[dict[str, Any]],
        lang: str,
    ) -> dict[str, list[list[str]]]:
        """Map schema images to VIN-specific groups2 ancestry.

        The hierarchy is shared across part-name searches for the same vehicle,
        so cache the image-to-path index briefly. Fetch each tree level with
        bounded concurrency instead of making hundreds of serial HTTP requests.
        """
        wanted = {
            self._image_key(schema.get("img"))
            for schema in schemas
            if self._image_key(schema.get("img"))
        }
        if not wanted:
            return {}

        cache_key = "|".join((
            str(catalog_id),
            str(base_params.get("carId", "")),
            str(base_params.get("criteria", "")),
        ))
        cached = self._catalog_paths_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return {key: cached[1][key] for key in wanted if key in cached[1]}

        roots_payload = await self._get(
            f"/catalogs/{catalog_id}/groups2/", dict(base_params), lang
        )
        frontier: list[tuple[dict[str, Any], list[str], int]] = [
            (root, [], 0) for root in self._rows(roots_payload)
        ]
        matches: dict[str, list[list[str]]] = {}
        visited: set[str] = set()
        visited_count = 0
        semaphore = asyncio.Semaphore(8)

        async def load_children(
            group_id: Any, depth: int, path: list[str]
        ) -> list[tuple[dict[str, Any], list[str], int]]:
            params = dict(base_params)
            params["groupId"] = group_id
            async with semaphore:
                payload = await self._get(
                    f"/catalogs/{catalog_id}/groups2/", params, lang
                )
            return [(child, path, depth) for child in self._rows(payload)]

        while frontier and visited_count < 500:
            next_frontier: list[tuple[dict[str, Any], list[str], int]] = []
            child_tasks = []
            for group, parent_path, depth in frontier:
                if depth > 8 or visited_count >= 500:
                    continue
                group_id = self._schema_group_id(group)
                if group_id is None:
                    continue
                key = str(group_id)
                if key in visited:
                    continue
                visited.add(key)
                visited_count += 1

                name = str(
                    group.get("name") or group.get("title") or group.get("description") or ""
                ).strip()
                path = parent_path + ([name] if name else [])
                image_key = self._image_key(group.get("img"))
                if image_key:
                    matches.setdefault(image_key, []).append(path)

                subgroup_hint = group.get("hasSubgroups", group.get("has_subgroups"))
                has_subgroups = subgroup_hint is None or self._truthy(subgroup_hint)
                if has_subgroups and depth < 8 and visited_count < 500:
                    child_tasks.append(load_children(group_id, depth + 1, path))

            if child_tasks:
                batches = await asyncio.gather(*child_tasks)
                for batch in batches:
                    next_frontier.extend(batch)
            frontier = next_frontier

        if len(self._catalog_paths_cache) >= 128:
            oldest = min(self._catalog_paths_cache, key=lambda key: self._catalog_paths_cache[key][0])
            self._catalog_paths_cache.pop(oldest, None)
        self._catalog_paths_cache[cache_key] = (time.monotonic() + 300, matches)
        return {key: matches[key] for key in wanted if key in matches}

    async def _groups_matching_schema_image(
        self,
        catalog_id: Any,
        base_params: dict[str, Any],
        schema_image: Any,
        query: str,
        lang: str,
    ) -> list[dict[str, Any]]:
        image_key = self._image_key(schema_image)
        if not image_key:
            return []
        query_text = query.lower()
        if any(term in query_text for term in ("тормоз", "колод", "диск", "brake", "rotor", "pad", "гальм")):
            category_terms = ("тормоз", "brake")
        elif any(term in query_text for term in ("амортиз", "shock", "strut", "подвес", "suspension", "сайлент", "bushing", "рычаг", "control arm")):
            category_terms = ("подвес", "suspension", "chassis")
        else:
            category_terms = ()

        root_payload = await self._get(
            f"/catalogs/{catalog_id}/groups2/", dict(base_params), lang
        )
        roots = self._rows(root_payload)
        selected_roots = [
            root for root in roots
            if not category_terms or any(term in str(root.get("name") or "").lower() for term in category_terms)
        ]
        # Search likely category roots first, then all remaining VIN roots if no
        # exact image match was found. Root labels are not a reliable filter in
        # every provider catalogue.
        fallback_roots = [root for root in roots if root not in selected_roots]

        matches: list[dict[str, Any]] = []
        visited: set[str] = set()
        visited_count = 0
        visited_summary: list[dict[str, Any]] = []

        async def walk(group: dict[str, Any], depth: int = 0) -> None:
            nonlocal visited_count
            if depth > 8 or visited_count >= 500:
                return
            group_id_value = self._schema_group_id(group)
            if group_id_value is None:
                return
            key = str(group_id_value)
            if key in visited:
                return
            visited.add(key)
            visited_count += 1
            if len(visited_summary) < 60:
                visited_summary.append({
                    "id": key,
                    "name": str(group.get("name") or group.get("title") or "")[:80],
                    "image": self._image_key(group.get("img"))[:180],
                    "hasSubgroups": group.get("hasSubgroups", group.get("has_subgroups")),
                })

            # hasParts is advisory metadata. The exact schema image plus a
            # complete parts2 response is the authoritative identity check.
            subgroup_hint = group.get("hasSubgroups", group.get("has_subgroups"))
            # A missing hint means unknown, not "no children". Recurse in that
            # case; stop only when the provider explicitly says false.
            has_subgroups = subgroup_hint is None or self._truthy(subgroup_hint)
            if self._image_key(group.get("img")) == image_key:
                matches.append(group)
            if not has_subgroups:
                return
            child_params = dict(base_params)
            child_params["groupId"] = group_id_value
            children = await self._get(
                f"/catalogs/{catalog_id}/groups2/", child_params, lang
            )
            for child in self._rows(children):
                await walk(child, depth + 1)

        for root in selected_roots:
            await walk(root)
        if not matches:
            for root in fallback_roots:
                await walk(root)
        if not matches:
            logger.warning(
                "TradeSoft schema image mapping miss: expected_image=%s roots=%s visited=%s nodes=%s",
                image_key[:180],
                [self._schema_group_id(root) for root in roots[:30]],
                visited_count,
                visited_summary,
            )
        return matches


    async def fetch_image(self, value: str) -> tuple[bytes, str]:
        raw = str(value or "").strip()
        if not raw:
            raise TradesoftError("invalid_image_url", "TradeSoft image URL is empty.")
        url = urljoin(BASE_URL + "/", raw)
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (host == "parts-catalogs.com" or host.endswith(".parts-catalogs.com")) or parsed.username or parsed.password:
            raise TradesoftError("invalid_image_url", "TradeSoft returned an untrusted image URL.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=5.0), follow_redirects=False) as client:
                response = await client.get(url, headers={
                    "Authorization": self._token,
                    "Accept": "image/*",
                })
        except httpx.RequestError:
            raise TradesoftError("image_unavailable", "TradeSoft image service is unreachable.") from None
        if response.status_code >= 400:
            raise TradesoftError("image_unavailable", f"TradeSoft image returned HTTP {response.status_code}.", response.status_code)
        mime = response.headers.get("content-type", "application/octet-stream").split(";")[0].strip().lower()
        if not mime.startswith("image/") or len(response.content) > 15 * 1024 * 1024:
            raise TradesoftError("invalid_image", "TradeSoft returned an unsupported image asset.")
        return response.content, mime

    async def lookup(
        self,
        identifier: str,
        mode: Literal["parts", "diagrams", "diagram", "groups", "models"] = "parts",
        query: str | None = None,
        lang: str = "en",
        group_id: str | int | None = None,
    ) -> dict[str, Any]:
        candidates = await self.decode(identifier, "vin", lang)
        if len(candidates) != 1:
            return {"status": "ambiguous", "candidates": candidates}
        car = candidates[0]
        catalog_id = car.get("catalogId")
        car_id = car.get("carId")
        criteria = car.get("criteria")
        if catalog_id is None or car_id is None:
            raise TradesoftError(
                "invalid_vehicle_record",
                "TradeSoft VIN response is missing catalogId or carId; further OEM lookup is unsafe.",
            )

        base_params: dict[str, Any] = {"carId": car_id}
        if criteria not in (None, ""):
            base_params["criteria"] = criteria

        if mode == "models":
            return {"vehicle": car, "catalogue": await self._get("/catalogs/", lang=lang)}

        if mode == "groups":
            params = dict(base_params)
            if group_id is not None:
                params["groupId"] = group_id
            groups = await self._get(f"/catalogs/{catalog_id}/groups2/", params, lang)
            return {"vehicle": car, "catalogId": catalog_id, "carId": car_id, "criteria": criteria, "groups": groups}

        if mode == "diagrams" or mode == "diagram":
            schemas = await self._get(f"/catalogs/{catalog_id}/schemas", base_params, lang)
            return {
                "vehicle": car,
                "catalogId": catalog_id,
                "carId": car_id,
                "criteria": criteria,
                "schemas": schemas,
            }

        if group_id is not None:
            params = dict(base_params)
            params["groupId"] = group_id
            parts = await self._get(f"/catalogs/{catalog_id}/parts2", params, lang)
            resolved_group_id = group_id
            selected_schema = None
            if query and query.strip():
                _, _, schema_rows = await self._search_schemas(catalog_id, car_id, query, lang)
                selected_schema = next(
                    (row for row in schema_rows if str(self._schema_group_id(row)) == str(group_id)),
                    None,
                )
                if not selected_schema or not selected_schema.get("img"):
                    raise TradesoftError(
                        "schema_identity_missing",
                        "TradeSoft did not return the selected schema image for this VIN and part query. The diagram was not accepted.",
                    )
                expected_image = self._image_key(selected_schema.get("img"))
                direct_image_matches = (
                    self._parts_payload_complete(parts)
                    and self._image_key(parts.get("img")) == expected_image
                )
                if not direct_image_matches:
                    matching_groups = await self._groups_matching_schema_image(
                        catalog_id, base_params, selected_schema.get("img"), query, lang
                    )
                    mapped = False
                    candidate_diagnostics: list[dict[str, Any]] = []
                    for group in matching_groups:
                        candidate_id = self._schema_group_id(group)
                        if candidate_id is None:
                            continue
                        candidate_params = dict(base_params)
                        candidate_params["groupId"] = candidate_id
                        try:
                            candidate_parts = await self._get(
                                f"/catalogs/{catalog_id}/parts2", candidate_params, lang
                            )
                        except TradesoftError as exc:
                            candidate_diagnostics.append({
                                "groupId": str(candidate_id),
                                "status": "provider_error",
                                "code": exc.code,
                            })
                            # One stale/unavailable group must not prevent checking
                            # the other groups that share this exact original image.
                            continue

                        candidate_groups = (
                            candidate_parts.get("partGroups")
                            or candidate_parts.get("part_groups")
                            or []
                        ) if isinstance(candidate_parts, dict) else []
                        candidate_parts_rows = (
                            candidate_parts.get("parts")
                            if isinstance(candidate_parts, dict)
                            and isinstance(candidate_parts.get("parts"), list)
                            else []
                        )
                        if not candidate_parts_rows and isinstance(candidate_groups, list):
                            candidate_parts_rows = [
                                part
                                for item in candidate_groups if isinstance(item, dict)
                                for part in (item.get("parts") or [])
                                if isinstance(part, dict)
                            ]
                        candidate_positions = (
                            candidate_parts.get("positions") or []
                            if isinstance(candidate_parts, dict) else []
                        )
                        candidate_image = self._image_key(
                            candidate_parts.get("img") if isinstance(candidate_parts, dict) else None
                        )
                        complete = self._parts_payload_complete(candidate_parts)
                        same_image = candidate_image == expected_image
                        raw_group_id = str(group.get("groupId") or group.get("group_id") or "")
                        raw_id = str(group.get("id") or group.get("Id") or "")
                        candidate_diagnostics.append({
                            "groupIdLength": len(str(candidate_id)),
                            "groupIdPrefix": str(candidate_id)[:20],
                            "id": raw_id[:24],
                            "groupId": raw_group_id[:24],
                            "keys": list(group.keys())[:16],
                            "name": str(group.get("name") or group.get("title") or "")[:48],
                            "complete": complete,
                            "sameImage": same_image,
                            "image": candidate_image[-72:],
                            "payloadKeys": list(candidate_parts.keys())[:16] if isinstance(candidate_parts, dict) else [],
                            "parts": len(candidate_parts_rows),
                            "positions": len(candidate_positions) if isinstance(candidate_positions, list) else 0,
                        })
                        if complete and same_image:
                            parts = candidate_parts
                            resolved_group_id = candidate_id
                            mapped = True
                            break
                    if not mapped:
                        logger.warning(
                            "TradeSoft parts2 schema mapping rejected: expected_image=%s matching_groups=%s candidates=%s",
                            expected_image[-120:],
                            len(matching_groups),
                            candidate_diagnostics[:12],
                        )
                        raise TradesoftError(
                            "schema_group_mapping_failed",
                            "TradeSoft returned no complete parts2 response matching the selected original schema image. "
                            f"VIN-specific groups checked: {len(matching_groups)}; "
                            f"candidate diagnostics: {candidate_diagnostics[:2]}. "
                            "The selection was stopped rather than guessing.",
                        )
            elif not self._parts_payload_complete(parts):
                raise TradesoftError(
                    "incomplete_parts_payload",
                    "TradeSoft did not return a complete parts2 diagram with positions and OE parts for the selected VIN-specific group.",
                )
            return {
                "vehicle": car,
                "catalogId": catalog_id,
                "carId": car_id,
                "criteria": criteria,
                "parts": parts,
                "selectedSchema": selected_schema,
                "resolvedGroupId": resolved_group_id,
            }

        if not query or not query.strip():
            raise TradesoftError("missing_query", "A part name is required for OEM catalogue search.")
        part_query = query.strip()
        suggestions, schemas, schema_rows = await self._search_schemas(
            catalog_id, car_id, part_query, lang
        )
        # A multi-result search, and every brake search (even a single schema),
        # needs VIN-specific hierarchy labels before we classify the actual brake system.
        brake_query = bool(re.search(
            r"тормоз|колод|диск|гальм|brake|rotor|pad|lining|drum|handbrake|parking brake",
            part_query,
            re.IGNORECASE,
        ))
        schema_paths: dict[str, list[list[str]]] = {}
        if len(schema_rows) > 1 or brake_query:
            schema_paths = await self._schema_catalog_paths(
                catalog_id, base_params, schema_rows, lang
            )
        for schema in schema_rows:
            image_key = self._image_key(schema.get("img"))
            paths = schema_paths.get(image_key, [])
            if paths:
                schema["catalogPath"] = paths[0] if len(paths) == 1 else paths
            # Axle labels are meaningful for brake-system selection only.
            # A path containing "front"/"rear" must never classify an engine,
            # transmission or other component as a front/rear brake candidate.
            if brake_query:
                axle = self._schema_axle(schema, paths)
                if axle:
                    schema["axle"] = axle
                brake_category = self._schema_brake_category(schema, paths)
                if brake_category:
                    schema["catalogCategory"], schema["catalogCategoryLabel"] = brake_category
        return {
            "vehicle": car,
            "catalogId": catalog_id,
            "carId": car_id,
            "criteria": criteria,
            "query": part_query,
            "suggestions": suggestions,
            "schemas": schemas,
            "note": "Select the matching original TradeSoft diagram. Its schema image is mapped to the VIN-specific groups2 leaf before parts2 is requested.",
        }
