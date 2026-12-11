"""Official public GOG API client (catalog & product details)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from good_old_finder.models import GogCatalogItem, GogFullDetails, is_valid_gog_url
from good_old_finder.rate_limiter import PoliteHttpClient

GOG_CATALOG_URL = "https://catalog.gog.com/v1/catalog"
GOG_PRODUCT_URL = "https://api.gog.com/products/{gog_id}"


def _normalize_image_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    if url.startswith("//"):
        return f"https:{url}"
    return url


def _format_gog_screenshot_url(raw: object) -> str | None:
    """Resolve `{formatter}` screenshot templates to `ggvgm`."""
    if isinstance(raw, str):
        url = raw.replace("{formatter}", "ggvgm")
        return _normalize_image_url(url)
    if isinstance(raw, dict):
        template = raw.get("formatter_template_url")
        if isinstance(template, str) and "{formatter}" in template:
            return _normalize_image_url(template.replace("{formatter}", "ggvgm"))
        formatted = raw.get("formatted_images")
        if isinstance(formatted, list):
            for entry in formatted:
                if isinstance(entry, dict) and entry.get("formatter_name") == "ggvgm":
                    return _normalize_image_url(entry.get("image_url"))
            for entry in formatted:
                if isinstance(entry, dict) and isinstance(entry.get("image_url"), str):
                    return _normalize_image_url(entry.get("image_url"))
    return None


def _extract_names(items: object) -> list[str]:
    if not isinstance(items, list):
        return []
    names: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
        elif isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    return names


def _build_gog_store_url(raw_url: str | None, slug: str | None) -> str:
    if isinstance(raw_url, str) and is_valid_gog_url(raw_url):
        return raw_url
    if isinstance(slug, str) and slug:
        return f"https://www.gog.com/en/game/{slug}"
    return "https://www.gog.com/en/games"


class GogClient:
    """Client for official public GOG catalog and product detail endpoints."""

    def __init__(self, http: PoliteHttpClient) -> None:
        self._http = http

    def fetch_catalog_page(
        self, page: int = 1, limit: int = 48
    ) -> tuple[list[GogCatalogItem], int]:
        """Fetch a single GOG catalog page, returning (items, total_pages)."""
        params: dict[str, str | int] = {
            "limit": limit,
            "page": page,
            "productType": "in:game,pack",
            "order": "desc:releaseDate",
        }
        resp = self._http.get(GOG_CATALOG_URL, params=params)
        payload: dict[str, Any] = resp.json()
        total_pages = int(payload.get("pages") or 1)
        products = payload.get("products") or []
        items: list[GogCatalogItem] = []
        for product in products:
            if not isinstance(product, dict):
                continue
            gog_id = str(product.get("id", "")).strip()
            title = str(product.get("title", "")).strip()
            if not gog_id or not title:
                continue
            url = _build_gog_store_url(product.get("storeLink"), product.get("slug"))
            screenshots: list[str] = []
            for raw_ss in product.get("screenshots") or []:
                resolved = _format_gog_screenshot_url(raw_ss)
                if resolved:
                    screenshots.append(resolved)
            cover = _normalize_image_url(
                product.get("coverHorizontal") or product.get("coverVertical")
            )
            items.append(
                GogCatalogItem(
                    gog_id=gog_id,
                    title=title,
                    url=url,
                    release_date=product.get("releaseDate"),
                    store_release_date=product.get("storeReleaseDate"),
                    developers=_extract_names(product.get("developers")),
                    publishers=_extract_names(product.get("publishers")),
                    genres=_extract_names(product.get("genres")),
                    tags=_extract_names(product.get("tags")),
                    cover_url=cover,
                    screenshots=screenshots,
                )
            )
        return items, total_pages

    def iter_catalog(
        self, max_pages: int | None = None, limit_per_page: int = 48
    ) -> Iterator[GogCatalogItem]:
        """Iterate across GOG catalog pages up to max_pages (or all pages if None)."""
        page = 1
        while True:
            items, total_pages = self.fetch_catalog_page(page=page, limit=limit_per_page)
            yield from items
            if page >= total_pages:
                break
            if max_pages is not None and page >= max_pages:
                break
            page += 1

    def fetch_product_details(
        self, gog_id: str, catalog_item: GogCatalogItem | None = None
    ) -> GogFullDetails:
        """Fetch full transient GOG product details via api.gog.com."""
        url = GOG_PRODUCT_URL.format(gog_id=gog_id)
        resp = self._http.get(url, params={"expand": "description,screenshots"})
        data: dict[str, Any] = resp.json()

        desc_obj = data.get("description") or {}
        desc_parts = [
            str(desc_obj.get("lead") or ""),
            str(desc_obj.get("full") or ""),
            str(desc_obj.get("whats_cool_about_it") or ""),
        ]
        description = "\n".join(part for part in desc_parts if part.strip())

        links = data.get("links") or {}
        store_url = _build_gog_store_url(
            catalog_item.url if catalog_item else links.get("product_card"),
            data.get("slug"),
        )
        product_card = links.get("product_card")
        if (
            not catalog_item
            and isinstance(product_card, str)
            and is_valid_gog_url(product_card)
        ):
            store_url = product_card

        screenshots: list[str] = []
        for raw_ss in data.get("screenshots") or []:
            resolved = _format_gog_screenshot_url(raw_ss)
            if resolved:
                screenshots.append(resolved)
        if not screenshots and catalog_item:
            screenshots = list(catalog_item.screenshots)

        images = data.get("images") or {}
        cover_url = (
            (catalog_item.cover_url if catalog_item else None)
            or _normalize_image_url(images.get("logo2x"))
            or _normalize_image_url(images.get("logo"))
            or _normalize_image_url(images.get("background"))
        )

        release_date = (
            (catalog_item.release_date if catalog_item else None)
            or data.get("release_date")
        )
        store_release_date = catalog_item.store_release_date if catalog_item else None

        return GogFullDetails(
            gog_id=str(data.get("id") or gog_id),
            title=str(data.get("title") or (catalog_item.title if catalog_item else "")),
            url=store_url,
            description=description,
            release_date=str(release_date) if release_date else None,
            store_release_date=str(store_release_date) if store_release_date else None,
            developers=list(catalog_item.developers) if catalog_item else [],
            publishers=list(catalog_item.publishers) if catalog_item else [],
            genres=list(catalog_item.genres) if catalog_item else [],
            tags=list(catalog_item.tags) if catalog_item else [],
            cover_url=cover_url,
            screenshots=screenshots,
        )
