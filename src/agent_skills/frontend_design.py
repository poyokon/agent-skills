#!/usr/bin/env python3
"""Initialize, compile, and validate cross-model frontend design contracts."""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

PLATFORMS = (
    "web-modern",
    "plugin-host",
    "macos-native",
    "win-fluent2",
    "ios-native",
    "android-m3e",
)
STACKS = ("web-css", "host-theme", "native")
STAGES = ("gate1", "gate2", "gate3")
DEFAULT_VERSION = "2026.12.0"
DEFAULT_MAX_LINES = 120
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9._-]*$")
TOKEN_SCALE_GROUPS = ("font", "space", "radius", "stroke")

PLATFORM_FAMILIES: dict[str, str] = {
    "web-modern": "web",
    "plugin-host": "plugin",
    "macos-native": "desktop",
    "win-fluent2": "desktop",
    "ios-native": "mobile",
    "android-m3e": "mobile",
}

DEFAULT_STYLES: dict[str, str] = {
    "web-modern": "clean-editorial",
    "plugin-host": "host-native",
    "macos-native": "apple-native-26",
    "win-fluent2": "fluent-compact",
    "ios-native": "ios-native-26",
    "android-m3e": "m3-expressive",
}

PLATFORM_DEFAULTS: dict[str, dict[str, Any]] = {
    "web-modern": {
        "viewports": ["390x844", "1440x900"],
        "min_target_default": 40,
        "min_target_compact": 32,
        "shell_hint": "AppShell with consistent top bar and responsive breakpoints",
    },
    "plugin-host": {
        "viewports": ["390x844", "1440x900"],
        "min_target_default": 44,
        "min_target_compact": 36,
        "shell_hint": "Host-provided page and multi-pane shell with aligned headers",
    },
    "macos-native": {
        "viewports": ["1024x768", "1440x900"],
        "min_target_default": 32,
        "min_target_compact": 28,
        "shell_hint": "Native split view with toolbar material restricted to chrome",
    },
    "win-fluent2": {
        "viewports": ["1024x768", "1440x900"],
        "min_target_default": 32,
        "min_target_compact": 28,
        "shell_hint": "NavigationView shell with Mica backdrop and 1px stroke depth",
    },
    "ios-native": {
        "viewports": ["390x844", "834x1194"],
        "min_target_default": 44,
        "min_target_compact": 44,
        "shell_hint": "Native tab and navigation stack respecting safe-area margins",
    },
    "android-m3e": {
        "viewports": ["390x844", "840x1200"],
        "min_target_default": 48,
        "min_target_compact": 48,
        "shell_hint": "Adaptive scaffold with standard motion for data views",
    },
}

STACK_DEFAULTS: dict[str, dict[str, Any]] = {
    "web-css": {
        "source_tokens_module": "src/design-system/tokens.css",
        "primitives_modules": ["src/design-system/primitives"],
        "shell_modules": ["src/design-system/shell"],
        "icon_system": {
            "library": "lucide-react",
            "component": "Icon",
            "source": "lucide-react",
            "forbidden_imports": ["react-icons", "@heroicons/react"],
        },
    },
    "host-theme": {
        "source_tokens_module": "client/ui/tokens.ts",
        "primitives_modules": ["client/ui/primitives.tsx"],
        "shell_modules": ["client/ui/shell.tsx"],
        "icon_system": {
            "library": "host-icon",
            "component": "Icon",
            "source": "host-ui",
            "forbidden_imports": ["lucide-react-native", "react-native-svg"],
        },
    },
    "native": {
        "source_tokens_module": "src/theme/tokens.json",
        "primitives_modules": ["src/theme/primitives"],
        "shell_modules": ["src/theme/shell"],
        "icon_system": {
            "library": "platform-symbols",
            "component": "SymbolIcon",
            "source": "platform-ui",
            "forbidden_imports": ["custom-inline-svg-icons"],
        },
    },
}

FALLBACK_ANTI_PATTERNS: tuple[dict[str, Any], ...] = (
    {
        "id": "ap-primitive-bypass-hardcoding",
        "severity": "P0",
        "platforms": ["all"],
        "tags": ["button", "card", "token", "color", "input", "primitive"],
        "gates": ["gate2"],
        "dont": "Hardcode raw hex/rgb colors, magic spacing, or raw controls.",
        "do": "Consume semantic tokens and shared controlled primitives.",
    },
    {
        "id": "ap-destructive-action-adjacent-to-primary",
        "severity": "P0",
        "platforms": ["all"],
        "tags": ["button", "form", "modal", "confirm", "danger", "action"],
        "gates": ["gate1", "gate2", "gate3"],
        "dont": "Place danger delete/reset directly beside primary save.",
        "do": "Isolate danger actions in ConfirmBar with Verb+Noun labels.",
    },
    {
        "id": "ap-incomplete-states-and-cross-view-leak",
        "severity": "P0",
        "platforms": ["all"],
        "tags": ["form", "list", "table", "search", "state", "empty", "loading"],
        "gates": ["gate1", "gate3"],
        "dont": "Ship happy-path only or leak selection/draft across tab switches.",
        "do": "Handle Loading/Empty/Error/Overflow/Disabled and clear stale state.",
    },
    {
        "id": "ap-adjacent-header-misalignment",
        "severity": "P1",
        "platforms": ["plugin-host", "macos-native", "win-fluent2", "web-modern"],
        "tags": ["header", "sidebar", "drawer", "shell", "layout", "navigation"],
        "gates": ["gate1", "gate3"],
        "dont": "Give adjacent sidebar, main, and drawer headers mismatched heights.",
        "do": "Share one header height token so borders align within 1px.",
    },
    {
        "id": "ap-responsive-media-query-inversion",
        "severity": "P0",
        "platforms": ["all"],
        "tags": ["layout", "responsive", "card", "grid", "table", "popover"],
        "gates": ["gate1", "gate3"],
        "dont": "Rely only on window width or stack borders that clip narrow panes.",
        "do": "Adapt by container width with zero horizontal overflow at 390px.",
    },
)


def resolve_design_dir(target: Path) -> tuple[Path, Path]:
    resolved = target.resolve()
    if resolved.name == ".design":
        return resolved.parent, resolved
    nested = resolved / ".design"
    if (resolved / "design.lock.json").is_file() and not nested.is_dir():
        return resolved.parent, resolved
    return resolved, nested


def find_builtin_anti_patterns() -> Path | None:
    raw_file = Path(__file__)
    resolved_file = raw_file.resolve()
    candidates = [
        raw_file.parent.parent / "references" / "anti-patterns.jsonl",
        resolved_file.parent.parent / "references" / "anti-patterns.jsonl",
    ]
    if len(resolved_file.parents) >= 3:
        candidates.append(
            resolved_file.parents[2]
            / "skills"
            / "frontend-design"
            / "references"
            / "anti-patterns.jsonl"
        )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = [part.strip().lower() for part in value.split(",") if part.strip()]
        return parts
    if isinstance(value, list):
        return [str(item).strip().lower() for item in value if str(item).strip()]
    return []


def load_anti_pattern_file(path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for lineno, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(
                f"Invalid JSONL in {path.name}:{lineno}: {error.msg}"
            ) from error
        if not isinstance(item, dict):
            raise ValueError(f"Expected JSON object in {path.name}:{lineno}")
        entry_id = _clean_text(item.get("id"))
        if not entry_id:
            raise ValueError(f"Missing anti-pattern id in {path.name}:{lineno}")
        entries.append(item)
    return entries


def normalize_anti_pattern(item: dict[str, Any]) -> dict[str, Any]:
    entry_id = _clean_text(item.get("id"))
    severity = _clean_text(item.get("severity") or item.get("level") or "P1").upper()
    if severity not in {"P0", "P1", "P2"}:
        severity = "P1"
    status = _clean_text(item.get("status") or "active").lower()
    platforms = _as_str_list(item.get("platforms") or item.get("platform") or ["all"])
    if not platforms:
        platforms = ["all"]
    tags = set(
        _as_str_list(item.get("tags"))
        + _as_str_list(item.get("components"))
        + _as_str_list(item.get("scope"))
        + _as_str_list(item.get("category"))
    )
    for part in re.split(r"[^a-z0-9]+", entry_id.lower()):
        if len(part) >= 3 and part != "ap":
            tags.add(part)
    gates = set(
        _as_str_list(item.get("gates"))
        + _as_str_list(item.get("gate"))
        + _as_str_list(item.get("stage"))
        + _as_str_list(item.get("enforcement"))
    )
    dont_text = _clean_text(
        item.get("dont")
        or item.get("bad")
        or item.get("anti_pattern")
        or item.get("symptom")
        or item.get("problem")
    )
    do_text = _clean_text(
        item.get("do")
        or item.get("good")
        or item.get("fix")
        or item.get("rule")
        or item.get("prevention")
    )
    raw_count = item.get("occurrences", item.get("count", 1))
    occurrences = raw_count if isinstance(raw_count, int) and raw_count > 0 else 1
    return {
        "id": entry_id,
        "severity": severity,
        "status": status,
        "platforms": platforms,
        "tags": sorted(tags),
        "gates": sorted(gates),
        "dont": dont_text or f"Avoid {entry_id}.",
        "do": do_text or "Follow the locked design contract and run all gates.",
        "occurrences": occurrences,
    }


def select_top_anti_patterns(
    entries: Sequence[dict[str, Any]],
    *,
    platform: str,
    components: Sequence[str],
    stage: str | None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for raw in entries:
        normalized = normalize_anti_pattern(raw)
        merged[normalized["id"]] = normalized

    active = [
        entry
        for entry in merged.values()
        if entry["status"] not in {"graduated", "deprecated", "archived"}
    ]
    comp_tokens = {token.strip().lower() for token in components if token.strip()}
    severity_weights = {"P0": 30, "P1": 20, "P2": 10}
    platform_lower = platform.lower()
    platform_family = PLATFORM_FAMILIES.get(platform_lower, "")
    stage_lower = stage.lower() if stage else ""

    def sort_key(entry: dict[str, Any]) -> tuple[int, str]:
        score = severity_weights.get(entry["severity"], 10)
        score += min(entry["occurrences"], 10)
        if platform_lower in entry["platforms"] or (
            platform_family and platform_family in entry["platforms"]
        ):
            score += 20
        elif "all" in entry["platforms"]:
            score += 5
        entry_tags = set(entry["tags"])
        text_blob = f"{entry['id']} {entry['dont']} {entry['do']}".lower()
        for token in comp_tokens:
            if token in entry_tags or token in text_blob:
                score += 40
        if stage_lower and any(stage_lower in gate for gate in entry["gates"]):
            score += 15
        return (-score, entry["id"])

    ranked = sorted(active, key=sort_key)
    return ranked[:limit]


def build_lock_payload(
    *,
    project: str,
    platform: str,
    stack: str,
    style: str,
    today: str,
) -> dict[str, Any]:
    platform_cfg = PLATFORM_DEFAULTS[platform]
    stack_cfg = STACK_DEFAULTS[stack]
    return {
        "schema_version": "1.0.0",
        "project": project,
        "platform_pack": platform,
        "stack_adapter": stack,
        "style_pack": style,
        "version": DEFAULT_VERSION,
        "last_verified": today,
        "source_tokens_module": stack_cfg["source_tokens_module"],
        "tokens_file": ".design/tokens.json",
        "contract_file": ".design/DESIGN_CONTRACT.md",
        "primitives_modules": list(stack_cfg["primitives_modules"]),
        "shell_modules": list(stack_cfg["shell_modules"]),
        "icon_system": dict(stack_cfg["icon_system"]),
        "typography": {
            "max_font_sizes_per_view": 4,
            "max_font_weights_per_view": 3,
            "defined_scale_tokens": ["small", "body", "title", "heading", "metric"],
        },
        "tiers": {
            "S": {
                "scope": "Copy tweak, single token fix, or <= 20-line non-layout fix",
                "gates": ["gate2_static"],
            },
            "M": {
                "scope": "Component, panel section, form validation, or state change",
                "gates": ["gate1_mini", "gate2_static", "gate3_targeted"],
            },
            "L": {
                "scope": "New screen, multi-pane shell, navigation, or modal workflow",
                "gates": ["gate1_full", "gate2_static", "gate3_full"],
            },
        },
        "thresholds": {
            "contract_max_lines": DEFAULT_MAX_LINES,
            "max_primary_cta_per_view": 1,
            "max_card_fields": 5,
            "max_card_inline_actions": 2,
            "max_container_border_nesting": 2,
            "max_toolbar_visible_actions": 7,
            "min_contrast_text_aa": 4.5,
            "min_contrast_ui_aa": 3.0,
            "min_target_size_default_px": platform_cfg["min_target_default"],
            "min_target_size_compact_px": platform_cfg["min_target_compact"],
            "min_target_size_pointer_aa_px": 24,
            "viewports": list(platform_cfg["viewports"]),
            "themes": ["light", "dark"],
        },
        "waivers": [],
    }


def build_tokens_payload(
    *,
    platform: str,
    stack: str,
    today: str,
) -> dict[str, Any]:
    stack_cfg = STACK_DEFAULTS[stack]
    if stack == "host-theme":
        color_section: dict[str, Any] = {
            "host": {
                key: {
                    "$type": "color",
                    "$value": f"{{host.theme.colors.{key}}}",
                }
                for key in (
                    "surface0",
                    "surface1",
                    "surface2",
                    "border",
                    "foreground",
                    "foregroundMuted",
                    "accent",
                    "accentForeground",
                    "statusSuccess",
                    "statusWarning",
                    "statusDanger",
                )
            },
            "derived": {
                "statusInfoLight": {"$type": "color", "$value": "#3B82F6"},
                "statusInfoDark": {"$type": "color", "$value": "#60A5FA"},
                "accentSoft": {
                    "$type": "color",
                    "$value": "alpha({color.host.accent}, dark ? 0.18 : 0.10)",
                },
            },
        }
    elif stack == "native":
        color_section = {
            "system": {
                "surface0": {"$type": "color", "$value": "{native.system.background}"},
                "surface1": {
                    "$type": "color",
                    "$value": "{native.system.secondaryBackground}",
                },
                "surface2": {"$type": "color", "$value": "{native.system.controlFill}"},
                "border": {"$type": "color", "$value": "{native.system.separator}"},
                "foreground": {"$type": "color", "$value": "{native.system.label}"},
                "foregroundMuted": {
                    "$type": "color",
                    "$value": "{native.system.secondaryLabel}",
                },
                "accent": {"$type": "color", "$value": "{native.system.accent}"},
                "accentForeground": {
                    "$type": "color",
                    "$value": "{native.system.accentForeground}",
                },
                "statusSuccess": {"$type": "color", "$value": "{native.system.green}"},
                "statusWarning": {"$type": "color", "$value": "{native.system.orange}"},
                "statusDanger": {"$type": "color", "$value": "{native.system.red}"},
                "statusInfo": {"$type": "color", "$value": "{native.system.blue}"},
            }
        }
    else:
        color_section = {
            "semantic": {
                "surface0": {
                    "$type": "color",
                    "$value": "#FFFFFF",
                    "$extensions": {"mode.dark": "#0F1115"},
                },
                "surface1": {
                    "$type": "color",
                    "$value": "#F6F7F9",
                    "$extensions": {"mode.dark": "#171B24"},
                },
                "surface2": {
                    "$type": "color",
                    "$value": "#E9EDF4",
                    "$extensions": {"mode.dark": "#232936"},
                },
                "border": {
                    "$type": "color",
                    "$value": "#CBD3DF",
                    "$extensions": {"mode.dark": "#334155"},
                },
                "foreground": {
                    "$type": "color",
                    "$value": "#111827",
                    "$extensions": {"mode.dark": "#F3F4F6"},
                },
                "foregroundMuted": {
                    "$type": "color",
                    "$value": "#4B5563",
                    "$extensions": {"mode.dark": "#9CA3AF"},
                },
                "accent": {
                    "$type": "color",
                    "$value": "#2563EB",
                    "$extensions": {"mode.dark": "#60A5FA"},
                },
                "accentForeground": {
                    "$type": "color",
                    "$value": "#FFFFFF",
                    "$extensions": {"mode.dark": "#0F1115"},
                },
                "statusSuccess": {
                    "$type": "color",
                    "$value": "#15803D",
                    "$extensions": {"mode.dark": "#4ADE80"},
                },
                "statusWarning": {
                    "$type": "color",
                    "$value": "#B45309",
                    "$extensions": {"mode.dark": "#FBBF24"},
                },
                "statusDanger": {
                    "$type": "color",
                    "$value": "#B91C1C",
                    "$extensions": {"mode.dark": "#F87171"},
                },
                "statusInfo": {
                    "$type": "color",
                    "$value": "#2563EB",
                    "$extensions": {"mode.dark": "#60A5FA"},
                },
            }
        }

    platform_cfg = PLATFORM_DEFAULTS[platform]
    return {
        "$metadata": {
            "format": "W3C-DTCG-aligned",
            "version": DEFAULT_VERSION,
            "lastVerified": today,
            "sourceTokensModule": stack_cfg["source_tokens_module"],
            "stackAdapter": stack,
            "wcagContrastFallback": {
                "minContrastRatio": 4.5,
                "uiComponentContrastRatio": 3.0,
            },
        },
        "color": color_section,
        "font": {
            "small": {"$type": "dimension", "$value": "12px"},
            "body": {"$type": "dimension", "$value": "14px"},
            "title": {"$type": "dimension", "$value": "16px"},
            "heading": {"$type": "dimension", "$value": "20px"},
            "metric": {"$type": "dimension", "$value": "28px"},
        },
        "space": {
            "xs": {"$type": "dimension", "$value": "4px"},
            "sm": {"$type": "dimension", "$value": "8px"},
            "md": {"$type": "dimension", "$value": "12px"},
            "lg": {"$type": "dimension", "$value": "16px"},
            "xl": {"$type": "dimension", "$value": "24px"},
            "xxl": {"$type": "dimension", "$value": "32px"},
        },
        "radius": {
            "small": {"$type": "dimension", "$value": "6px"},
            "medium": {"$type": "dimension", "$value": "8px"},
            "large": {"$type": "dimension", "$value": "12px"},
        },
        "stroke": {
            "none": {"$type": "dimension", "$value": "0px"},
            "thin": {"$type": "dimension", "$value": "1px"},
        },
        "layout": {
            "buttonTargetDefault": {
                "$type": "dimension",
                "$value": f"{platform_cfg['min_target_default']}px",
            },
            "buttonTargetCompact": {
                "$type": "dimension",
                "$value": f"{platform_cfg['min_target_compact']}px",
            },
            "contentMaxWidth": {"$type": "dimension", "$value": "760px"},
        },
    }


def render_contract(
    lock: dict[str, Any],
    tokens: dict[str, Any],
    top_anti_patterns: Sequence[dict[str, Any]],
    *,
    components: Sequence[str] = (),
    stage: str | None = None,
    max_lines: int = DEFAULT_MAX_LINES,
) -> str:
    project = str(lock.get("project", "project"))
    platform = str(lock.get("platform_pack", "web-modern"))
    stack = str(lock.get("stack_adapter", "web-css"))
    style = str(lock.get("style_pack", "default"))
    version = str(lock.get("version", DEFAULT_VERSION))
    source_tokens = str(lock.get("source_tokens_module", "src/tokens"))
    tokens_file = str(lock.get("tokens_file", ".design/tokens.json"))
    primitives = ", ".join(
        f"`{item}`"
        for item in lock.get("primitives_modules", [])
        if isinstance(item, str)
    )
    shells = ", ".join(
        f"`{item}`" for item in lock.get("shell_modules", []) if isinstance(item, str)
    )
    icon_cfg = lock.get("icon_system", {})
    icon_lib = icon_cfg.get("library", "single-icon-set")
    icon_comp = icon_cfg.get("component", "Icon")
    forbidden_icons = ", ".join(
        f"`{item}`"
        for item in icon_cfg.get("forbidden_imports", [])
        if isinstance(item, str)
    )
    thresholds = lock.get("thresholds", {})
    typography = lock.get("typography", {})
    max_fonts = typography.get("max_font_sizes_per_view", 4)
    max_cta = thresholds.get("max_primary_cta_per_view", 1)
    max_fields = thresholds.get("max_card_fields", 5)
    max_inline = thresholds.get("max_card_inline_actions", 2)
    max_nesting = thresholds.get("max_container_border_nesting", 2)
    max_toolbar = thresholds.get("max_toolbar_visible_actions", 7)
    min_text_aa = thresholds.get("min_contrast_text_aa", 4.5)
    min_ui_aa = thresholds.get("min_contrast_ui_aa", 3.0)
    min_target = thresholds.get("min_target_size_default_px", 44)
    viewports = " / ".join(
        f"`{vp}`" for vp in thresholds.get("viewports", ["390x844", "1440x900"])
    )
    themes = " + ".join(str(t) for t in thresholds.get("themes", ["light", "dark"]))
    font_keys = ", ".join(
        f"`{k}:{v.get('$value', '')}`"
        for k, v in tokens.get("font", {}).items()
        if isinstance(v, dict)
    )

    lines: list[str] = [
        f"# {project} Frontend Design Contract",
        "",
        f"> Lock: `.design/design.lock.json` (`{platform}` / `{stack}` / `{style}` / `{version}`)",
        f"> Tokens: `{tokens_file}` -> `{source_tokens}` (WCAG text `>= {min_text_aa}:1`, UI `>= {min_ui_aa}:1`)",
        "> Any model editing UI MUST follow this contract. Do not invent colors, spacing, icons, or shells.",
    ]
    if components or stage:
        scope_parts: list[str] = []
        if stage:
            scope_parts.append(f"stage=`{stage}`")
        if components:
            scope_parts.append("components=" + ",".join(f"`{c}`" for c in components))
        lines.append(f"> Active Slice: {' | '.join(scope_parts)}")

    lines.extend(
        [
            "",
            "## 1. Controlled Primitives & Hard Boundaries",
            "",
            f"- **Tokens (`{source_tokens}`)**: Consume semantic color, spacing, radius, and stroke tokens only; zero new raw hex/rgb literals or magic `px` values in business views.",
            f"- **Primitives ({primitives or 'shared primitives'})**: Compose UI from controlled primitives; do not bypass shared buttons, inputs, dialogs, or banners.",
            f"- **Shells ({shells or 'shared shell'})**: Keep navigation chrome, header height, and breakpoints consistent across sibling panes.",
            f"- **Icons**: Use `{icon_comp}` (`{icon_lib}`) exclusively; forbidden icon imports: {forbidden_icons or 'none'}.",
            "- **Primary vs. Danger Separation**: Isolate destructive delete/reset actions into explicit confirmation controls with Verb+Noun labels and `busy`/`disabled` double-submit guards.",
            f"- **Typography Scale**: {font_keys or 'use locked font scale'} (`<= {max_fonts}` active sizes per view).",
            "",
            "## 2. Tier S / M / L Execution & Gate 1 Budgets",
            "",
            "| Tier | Scope | Required Gates |",
            "|---|---|---|",
        ]
    )
    tiers = lock.get("tiers", {})
    for tier_key in ("S", "M", "L"):
        tier = tiers.get(tier_key, {})
        scope = str(tier.get("scope", ""))
        gates = ", ".join(str(g) for g in tier.get("gates", []))
        lines.append(f"| **{tier_key}** | {scope} | `{gates}` |")

    lines.extend(
        [
            "",
            "**Gate 1 Mandatory Budgets (verify before Tier M/L UI code)**:",
            f"- Single view: `<= {max_cta}` primary CTA; `<= {max_fonts}` font sizes; `<= {max_toolbar}` visible toolbar actions; nested bordered containers `<= {max_nesting}` layers.",
            f"- Card / row: `<= {max_fields}` visible fields; `<= {max_inline}` inline actions (move overflow to menu/inspector).",
            "- **Five-State + Cleanup Matrix**: Specify `Loading`, `Empty` (next-step CTA), `Error` (cause + retry), `Overflow` (truncate/wrap), `Disabled/ReadOnly`, plus stale state cleanup on route/search exit.",
            "",
            "## 3. Top-5 Active Anti-Patterns (DON'T / DO)",
            "",
        ]
    )
    for idx, entry in enumerate(top_anti_patterns[:5], start=1):
        lines.append(f"{idx}. **`{entry['id']}`** (`{entry['severity']}`)")
        lines.append(f"   - **DON'T**: {entry['dont']}")
        lines.append(f"   - **DO**: {entry['do']}")

    lines.extend(
        [
            "",
            "## 4. Gate 2 & Gate 3 Verification Rubric",
            "",
            "- **Gate 2 (Static Ratchet)**: Enforce contract integrity, zero new hardcoded hex/rgb values, controlled primitive usage, and primary/danger separation in CI.",
            f"- **Gate 3 (Visual Critic)**: Capture {viewports} ({themes}) in an independent critic session; pass requires **0 P0 defects** (max 2 auto-fix rounds before escalating to Gate 1):",
            "  1. **Overflow & Alignment (P0)**: `scrollWidth <= clientWidth`, zero clipped text or colliding controls, sibling headers aligned (`<= 1px`).",
            f"  2. **Contrast & Targets (P0)**: Text `>= {min_text_aa}:1`, UI/focus `>= {min_ui_aa}:1`, default hit targets `>= {min_target}px`.",
            "  3. **Hierarchy & States (P0/P1)**: Single primary focus, all 5 states rendered cleanly, no decorative AI-slop gradients or Glass-on-Glass stacking.",
        ]
    )

    if len(lines) > max_lines:
        raise ValueError(
            f"Compiled DESIGN_CONTRACT.md has {len(lines)} lines, exceeding limit {max_lines}."
        )
    return "\n".join(lines) + "\n"


def _validate_dtcg_group(group: Any, group_name: str, errors: list[str]) -> None:
    if not isinstance(group, dict) or not group:
        errors.append(f"tokens.json missing non-empty '{group_name}' token group.")
        return
    for key, value in group.items():
        if not isinstance(value, dict) or "$type" not in value or "$value" not in value:
            errors.append(
                f"tokens.json '{group_name}.{key}' must be a DTCG token with $type and $value."
            )


def validate_design_dir(
    target: Path, *, max_lines: int = DEFAULT_MAX_LINES
) -> tuple[bool, list[str], dict[str, Any]]:
    _, design_dir = resolve_design_dir(target)
    lock_path = design_dir / "design.lock.json"
    tokens_path = design_dir / "tokens.json"
    contract_path = design_dir / "DESIGN_CONTRACT.md"

    errors: list[str] = [
        f"Missing required design file: {required_path.name}"
        for required_path in (lock_path, tokens_path, contract_path)
        if not required_path.is_file()
    ]

    lock: dict[str, Any] = {}
    tokens: dict[str, Any] = {}
    contract_lines: list[str] = []

    if lock_path.is_file():
        try:
            parsed = json.loads(lock_path.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                errors.append("design.lock.json root must be a JSON object.")
            else:
                lock = parsed
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            errors.append(f"design.lock.json is not valid JSON: {error}")

    if tokens_path.is_file():
        try:
            parsed = json.loads(tokens_path.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                errors.append("tokens.json root must be a JSON object.")
            else:
                tokens = parsed
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            errors.append(f"tokens.json is not valid JSON: {error}")

    contract_text = ""
    if contract_path.is_file():
        try:
            contract_text = contract_path.read_text(encoding="utf-8")
            contract_lines = (
                contract_text.strip().splitlines() if contract_text.strip() else []
            )
        except (OSError, UnicodeError) as error:
            errors.append(f"DESIGN_CONTRACT.md could not be read: {error}")

    if lock:
        for field in (
            "schema_version",
            "project",
            "platform_pack",
            "stack_adapter",
            "style_pack",
            "version",
            "source_tokens_module",
            "tokens_file",
            "contract_file",
        ):
            val = lock.get(field)
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"design.lock.json missing non-empty string field '{field}'."
                )

        platform_pack = lock.get("platform_pack")
        if isinstance(platform_pack, str) and platform_pack not in PLATFORMS:
            errors.append(
                f"design.lock.json unsupported platform_pack {platform_pack!r}; expected one of {', '.join(PLATFORMS)}."
            )

        stack_adapter = lock.get("stack_adapter")
        if isinstance(stack_adapter, str) and not SLUG_RE.fullmatch(stack_adapter):
            errors.append(
                f"design.lock.json invalid stack_adapter {stack_adapter!r}; expected lowercase slug."
            )

        last_verified = lock.get("last_verified")
        if not isinstance(last_verified, str) or not ISO_DATE_RE.fullmatch(
            last_verified
        ):
            errors.append(
                "design.lock.json last_verified must use ISO YYYY-MM-DD format."
            )

        for list_field in ("primitives_modules", "shell_modules"):
            entries = lock.get(list_field)
            if (
                not isinstance(entries, list)
                or not entries
                or not all(isinstance(item, str) and item.strip() for item in entries)
            ):
                errors.append(
                    f"design.lock.json '{list_field}' must be a non-empty string list."
                )

        icon_system = lock.get("icon_system")
        if not isinstance(icon_system, dict):
            errors.append("design.lock.json missing object 'icon_system'.")
        else:
            errors.extend(
                f"design.lock.json icon_system.{icon_key} must be a non-empty string."
                for icon_key in ("library", "component", "source")
                if not isinstance(icon_system.get(icon_key), str)
                or not icon_system[icon_key].strip()
            )

        typography = lock.get("typography")
        if not isinstance(typography, dict):
            errors.append("design.lock.json missing object 'typography'.")
        else:
            max_fonts = typography.get("max_font_sizes_per_view")
            if not isinstance(max_fonts, int) or max_fonts < 1 or max_fonts > 4:
                errors.append(
                    "design.lock.json typography.max_font_sizes_per_view must be an integer between 1 and 4."
                )

        tiers = lock.get("tiers")
        if not isinstance(tiers, dict):
            errors.append("design.lock.json missing object 'tiers'.")
        else:
            for tier_key in ("S", "M", "L"):
                tier_val = tiers.get(tier_key)
                if not isinstance(tier_val, dict):
                    errors.append(f"design.lock.json missing tier '{tier_key}'.")
                    continue
                if (
                    not isinstance(tier_val.get("scope"), str)
                    or not tier_val["scope"].strip()
                ):
                    errors.append(
                        f"design.lock.json tiers.{tier_key}.scope must be non-empty."
                    )
                gates = tier_val.get("gates")
                if not isinstance(gates, list) or not gates:
                    errors.append(
                        f"design.lock.json tiers.{tier_key}.gates must be a non-empty list."
                    )

        thresholds = lock.get("thresholds")
        effective_max_lines = max_lines
        if not isinstance(thresholds, dict):
            errors.append("design.lock.json missing object 'thresholds'.")
        else:
            lock_max_lines = thresholds.get("contract_max_lines")
            if (
                not isinstance(lock_max_lines, int)
                or lock_max_lines < 1
                or lock_max_lines > DEFAULT_MAX_LINES
            ):
                errors.append(
                    f"design.lock.json thresholds.contract_max_lines must be 1..{DEFAULT_MAX_LINES}."
                )
            else:
                effective_max_lines = min(max_lines, lock_max_lines)
            min_contrast = thresholds.get("min_contrast_text_aa")
            if not isinstance(min_contrast, (int, float)) or min_contrast < 4.5:
                errors.append(
                    "design.lock.json thresholds.min_contrast_text_aa must be >= 4.5."
                )
            max_cta = thresholds.get("max_primary_cta_per_view")
            if not isinstance(max_cta, int) or max_cta < 1:
                errors.append(
                    "design.lock.json thresholds.max_primary_cta_per_view must be >= 1."
                )
            for req_list in ("viewports", "themes"):
                val = thresholds.get(req_list)
                if not isinstance(val, list) or not val:
                    errors.append(
                        f"design.lock.json thresholds.{req_list} must be a non-empty list."
                    )
    else:
        effective_max_lines = max_lines

    if tokens:
        metadata = tokens.get("$metadata")
        if not isinstance(metadata, dict) or not metadata.get("format"):
            errors.append("tokens.json missing $metadata.format.")
        color_obj = tokens.get("color")
        if not isinstance(color_obj, dict) or not color_obj:
            errors.append("tokens.json missing non-empty 'color' section.")
        for group in TOKEN_SCALE_GROUPS:
            _validate_dtcg_group(tokens.get(group), group, errors)
        if lock and isinstance(tokens.get("$metadata"), dict):
            token_src = tokens["$metadata"].get("sourceTokensModule")
            lock_src = lock.get("source_tokens_module")
            if (
                isinstance(token_src, str)
                and isinstance(lock_src, str)
                and token_src != lock_src
            ):
                errors.append(
                    f"tokens.json $metadata.sourceTokensModule ({token_src!r}) does not match design.lock.json ({lock_src!r})."
                )

    if contract_path.is_file():
        if not contract_lines:
            errors.append("DESIGN_CONTRACT.md must not be empty.")
        elif len(contract_lines) > effective_max_lines:
            errors.append(
                f"DESIGN_CONTRACT.md has {len(contract_lines)} lines, exceeding limit {effective_max_lines}."
            )
        if lock:
            expected_refs = [
                ".design/design.lock.json",
                str(lock.get("tokens_file", ".design/tokens.json")),
                str(lock.get("source_tokens_module", "")),
            ]
            errors.extend(
                f"DESIGN_CONTRACT.md missing cross-reference to {ref!r}."
                for ref in expected_refs
                if ref and ref not in contract_text
            )

    project_ap = design_dir / "anti-patterns.jsonl"
    if project_ap.is_file():
        try:
            load_anti_pattern_file(project_ap)
        except (OSError, UnicodeError, ValueError) as error:
            errors.append(str(error))

    summary = {
        "valid": len(errors) == 0,
        "design_dir": str(design_dir),
        "contract_lines": len(contract_lines),
        "max_lines": effective_max_lines,
        "errors": errors,
    }
    return len(errors) == 0, errors, summary


def collect_anti_patterns(
    design_dir: Path, extra_path: Path | None
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = list(FALLBACK_ANTI_PATTERNS)
    builtin = find_builtin_anti_patterns()
    if builtin is not None:
        collected = load_anti_pattern_file(builtin)
    project_ap = design_dir / "anti-patterns.jsonl"
    if project_ap.is_file():
        collected.extend(load_anti_pattern_file(project_ap))
    if extra_path is not None:
        if not extra_path.is_file():
            raise ValueError(f"Anti-patterns file not found: {extra_path}")
        collected.extend(load_anti_pattern_file(extra_path))
    return collected


def cmd_init(args: argparse.Namespace) -> int:
    if not SLUG_RE.fullmatch(args.project):
        print(
            "Project name must be a lowercase slug (letters, digits, '.', '_', '-').",
            file=sys.stderr,
        )
        return 1
    _, design_dir = resolve_design_dir(args.dir)
    targets = (
        design_dir / "design.lock.json",
        design_dir / "tokens.json",
        design_dir / "DESIGN_CONTRACT.md",
    )
    existing = [path.name for path in targets if path.exists()]
    if existing and not args.force:
        print(
            f"Refusing to overwrite existing files in {design_dir}: {', '.join(existing)} (pass --force to overwrite).",
            file=sys.stderr,
        )
        return 1

    today = datetime.date.today().isoformat()
    style = args.style or DEFAULT_STYLES[args.platform]
    lock = build_lock_payload(
        project=args.project,
        platform=args.platform,
        stack=args.stack,
        style=style,
        today=today,
    )
    tokens = build_tokens_payload(
        platform=args.platform,
        stack=args.stack,
        today=today,
    )
    entries = collect_anti_patterns(design_dir, None)
    top_ap = select_top_anti_patterns(
        entries, platform=args.platform, components=(), stage=None, limit=5
    )
    contract = render_contract(lock, tokens, top_ap)

    design_dir.mkdir(parents=True, exist_ok=True)
    (design_dir / "design.lock.json").write_text(
        json.dumps(lock, indent=2) + "\n", encoding="utf-8"
    )
    (design_dir / "tokens.json").write_text(
        json.dumps(tokens, indent=2) + "\n", encoding="utf-8"
    )
    (design_dir / "DESIGN_CONTRACT.md").write_text(contract, encoding="utf-8")

    payload = {
        "initialized": True,
        "design_dir": str(design_dir),
        "files": [
            ".design/design.lock.json",
            ".design/tokens.json",
            ".design/DESIGN_CONTRACT.md",
        ],
        "platform_pack": args.platform,
        "stack_adapter": args.stack,
        "style_pack": style,
        "contract_lines": len(contract.splitlines()),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Initialized design contract in {design_dir} ({args.platform} / {args.stack} / {style}, {payload['contract_lines']} lines)."
        )
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    _, design_dir = resolve_design_dir(args.dir)
    lock_path = design_dir / "design.lock.json"
    tokens_path = design_dir / "tokens.json"
    if not lock_path.is_file() or not tokens_path.is_file():
        print(
            f"Missing design.lock.json or tokens.json in {design_dir}. Run init first.",
            file=sys.stderr,
        )
        return 1
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
        if not isinstance(lock, dict) or not isinstance(tokens, dict):
            raise ValueError("design.lock.json and tokens.json must be JSON objects.")
        entries = collect_anti_patterns(design_dir, args.anti_patterns)
        components = [
            part.strip() for part in (args.components or "").split(",") if part.strip()
        ]
        platform = str(lock.get("platform_pack", "web-modern"))
        top_ap = select_top_anti_patterns(
            entries,
            platform=platform,
            components=components,
            stage=args.stage,
            limit=5,
        )
        contract = render_contract(
            lock,
            tokens,
            top_ap,
            components=components,
            stage=args.stage,
            max_lines=args.max_lines,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1

    contract_path = design_dir / "DESIGN_CONTRACT.md"
    if args.write:
        contract_path.write_text(contract, encoding="utf-8")

    payload = {
        "written": bool(args.write),
        "contract_path": str(contract_path),
        "contract_lines": len(contract.splitlines()),
        "selected_anti_patterns": [item["id"] for item in top_ap],
        "content": contract,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    elif args.write:
        print(
            f"Compiled {contract_path} ({payload['contract_lines']} lines, {len(top_ap)} anti-patterns)."
        )
    else:
        sys.stdout.write(contract)
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    valid, errors, summary = validate_design_dir(args.dir, max_lines=args.max_lines)
    if args.json:
        print(json.dumps(summary, indent=2))
    elif valid:
        print(
            f"Design contract valid: {summary['design_dir']} ({summary['contract_lines']}/{summary['max_lines']} lines)."
        )
    else:
        print(
            f"Design contract validation failed ({len(errors)} issue(s)):",
            file=sys.stderr,
        )
        for error in errors:
            print(f"- {error}", file=sys.stderr)
    return 0 if valid else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="frontend_design.py",
        description="Initialize, compile, and validate cross-model frontend design contracts.",
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init",
        help="Scaffold .design/{design.lock.json,tokens.json,DESIGN_CONTRACT.md}",
        allow_abbrev=False,
    )
    init_parser.add_argument(
        "--dir",
        type=Path,
        default=Path("."),
        help="Target project or .design directory",
    )
    init_parser.add_argument(
        "--project", required=True, help="Project slug recorded in design.lock.json"
    )
    init_parser.add_argument(
        "--platform",
        required=True,
        choices=PLATFORMS,
        help="Target platform pack",
    )
    init_parser.add_argument(
        "--stack",
        required=True,
        choices=STACKS,
        help="Token and primitive stack adapter",
    )
    init_parser.add_argument(
        "--style", help="Style pack identifier (defaults per platform)"
    )
    init_parser.add_argument(
        "--force", action="store_true", help="Overwrite existing .design/ files"
    )
    init_parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON output"
    )
    init_parser.set_defaults(handler=cmd_init)

    compile_parser = subparsers.add_parser(
        "compile",
        help="Compile a compact DESIGN_CONTRACT.md (<= 120 lines) with Top-5 anti-patterns",
        allow_abbrev=False,
    )
    compile_parser.add_argument(
        "--dir",
        type=Path,
        default=Path("."),
        help="Target project or .design directory",
    )
    compile_parser.add_argument(
        "--components",
        help="Comma-separated component keywords to prioritize relevant anti-patterns",
    )
    compile_parser.add_argument(
        "--stage",
        choices=STAGES,
        help="Focus contract slice on a specific gate stage",
    )
    compile_parser.add_argument(
        "--anti-patterns",
        type=Path,
        help="Optional extra JSONL file of project anti-patterns",
    )
    compile_parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help="Maximum allowed line count for DESIGN_CONTRACT.md (default: 120)",
    )
    compile_parser.add_argument(
        "--write",
        action="store_true",
        help="Write compiled contract directly to .design/DESIGN_CONTRACT.md",
    )
    compile_parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON output"
    )
    compile_parser.set_defaults(handler=cmd_compile)

    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate .design/ lock, tokens, and compact contract integrity",
        allow_abbrev=False,
    )
    validate_parser.add_argument(
        "--dir",
        type=Path,
        default=Path("."),
        help="Target project or .design directory",
    )
    validate_parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help="Maximum allowed line count for DESIGN_CONTRACT.md (default: 120)",
    )
    validate_parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON output"
    )
    validate_parser.set_defaults(handler=cmd_validate)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
