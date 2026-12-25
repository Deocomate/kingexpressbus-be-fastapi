"""Map website domain/ORM objects to public API schemas."""

from __future__ import annotations

from app.application.catalog import html_sanitize
from app.application.website.public_content import OfficeRow, RouteStopRow
from app.core.config import get_settings
from app.infrastructure.persistence.models import Menu, Route, WebProfile
from app.presentation.schemas.public import (
    MenuNodeOut,
    OfficeOut,
    OfficeProvinceGroupOut,
    RouteDetailOut,
    RouteListOut,
    RouteStopPublicOut,
    WebProfileOut,
)


def web_profile_to_out(profile: WebProfile) -> WebProfileOut:
    return WebProfileOut(
        id=profile.id,
        profile_name=profile.profile_name,
        # Hidden until SePay bank info + webhook key are configured.
        online_payment_enabled=bool(profile.online_payment_enabled)
        and get_settings().sepay_enabled,
        title=profile.title,
        description=profile.description,
        logo_url=profile.logo_url,
        favicon_url=profile.favicon_url,
        email=profile.email,
        phone=profile.phone,
        hotline=profile.hotline,
        whatsapp=profile.visible_whatsapp,
        whatsapp_status=profile.whatsapp_status,
        whatsapp_2=profile.visible_whatsapp_2,
        whatsapp_2_status=profile.whatsapp_2_status,
        address=profile.address,
        facebook_url=profile.facebook_url,
        zalo_url=profile.zalo_url,
        map_embedded=html_sanitize.sanitize_map(profile.map_embedded),
        policy_content=html_sanitize.sanitize(profile.policy_content),
        introduction_content=html_sanitize.sanitize(profile.introduction_content),
    )


def build_menu_tree(menus: list[Menu]) -> list[MenuNodeOut]:
    by_parent: dict[int, list[Menu]] = {}
    for m in menus:
        pid = m.parent_id if m.parent_id is not None else -1
        by_parent.setdefault(pid, []).append(m)

    def children_of(parent_id: int, depth: int = 0) -> list[MenuNodeOut]:
        if depth > 4:
            return []
        nodes = sorted(by_parent.get(parent_id, []), key=lambda x: (-x.priority, x.id))
        return [
            MenuNodeOut(
                id=m.id,
                name=m.name,
                url=m.url,
                parent_id=m.parent_id,
                priority=m.priority,
                type=m.type,
                related_id=m.related_id,
                children=children_of(m.id, depth + 1),
            )
            for m in nodes
        ]

    return children_of(-1)


def offices_grouped_by_province(rows: list[OfficeRow]) -> list[OfficeProvinceGroupOut]:
    groups: dict[int, OfficeProvinceGroupOut] = {}
    order: list[int] = []
    for row in rows:
        group = groups.get(row.province_id)
        if group is None:
            group = OfficeProvinceGroupOut(
                province_id=row.province_id,
                province_name=row.province_name,
                offices=[],
            )
            groups[row.province_id] = group
            order.append(row.province_id)
        group.offices.append(
            OfficeOut(
                id=row.id,
                name=row.name,
                address=row.address,
                district_name=row.district_name,
                map_url=row.map_url,
                latitude=row.latitude,
                longitude=row.longitude,
            )
        )
    return [groups[pid] for pid in order]


def route_detail_to_out(route: Route, stops: list[RouteStopRow]) -> RouteDetailOut:
    base = RouteListOut.model_validate(route).model_dump()
    return RouteDetailOut(
        **base,
        title=route.title,
        description=route.description,
        content=html_sanitize.sanitize(route.content),
        image_list_url=route.image_list_url,
        stops=[
            RouteStopPublicOut(
                stop_id=row.stop_id,
                name=row.name,
                address=row.address,
                stop_type=row.stop_type,
                district_name=row.district_name,
                province_name=row.province_name,
                map_url=row.map_url,
                latitude=row.latitude,
                longitude=row.longitude,
            )
            for row in stops
        ],
    )
