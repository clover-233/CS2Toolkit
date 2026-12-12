from .mvp_banner_layout import normalize_mvp_banner_layout


MVP_AWARD = '最多击杀 MVP（{kills}杀）'
MVP_COVER_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp'}


def mvp_banner_settings(value):
    value = value if isinstance(value, dict) else {}
    kills = value.get('kills')
    seconds = value.get('seconds')
    font_family = value.get('font_family')
    return {
        'enabled': value.get('enabled') is True,
        'count_enabled': value.get('count_enabled') is True,
        'avatar': value['avatar'] if isinstance(value.get('avatar'), str) else '',
        'music_cover': value['music_cover'] if isinstance(value.get('music_cover'), str) else '',
        'name': value['name'].strip()[:48] if isinstance(value.get('name'), str) else '',
        'music': value['music'].strip()[:100] if isinstance(value.get('music'), str) else '',
        'award': (value['award'].strip()[:80] or MVP_AWARD) if isinstance(value.get('award'), str) else MVP_AWARD,
        'font_family': font_family.strip()[:128] if isinstance(font_family, str) else '',
        'kills': kills if type(kills) is int and 0 <= kills <= 99 else None,
        'seconds': max(1, min(15, seconds)) if type(seconds) is int else 11,
        'layout': normalize_mvp_banner_layout(value.get('layout')),
    }


def portable_mvp_banner_settings(value):
    settings = mvp_banner_settings(value)
    settings.pop('avatar')
    return settings
