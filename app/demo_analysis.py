"""Parse a CS2 demo into minimal 2D round data for the local viewer.

Only the "map2d" feature is implemented here: round boundaries, sampled
player positions, kill/bomb events and basic player metadata. Voice and 3D
view data are intentionally left out of this first version.
"""
from __future__ import annotations

import ast
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import demoparser2
import numpy as np
import pandas as pd

APP_DIR = Path(__file__).resolve().parent
MAPS_DIR = APP_DIR / "assets" / "maps"
MAPS_CONFIG_PATH = MAPS_DIR / "maps.json"

SCHEMA_VERSION = 4
LOSS_BONUS_BASE = 1400
LOSS_BONUS_STEP = 500
LOSS_BONUS_MAX_PIPS = 4
LOSS_BONUS_START_PIPS = 1
PLANT_LOSS_BONUS = 600
SAMPLE_HZ = 10.0

# Approximate radar pixel centers for the two Dust2 bombsites. The site field
# emitted by demo events is mapped through the planter/defuser position first,
# so we do not rely on the numeric site code alone.
SITE_CENTERS = {"A": (819.2, 163.8), "B": (215.0, 122.9)}
SITE_CODE_MAP = {952: "A", 953: "B"}

MONEY_PROP = "CCSPlayerController.CCSPlayerController_InGameMoneyServices.m_iAccount"
MAX_GRENADE_POINTS = 48
FIRE_GAP_TICKS = 16
FIRE_MAX_TICKS = 80

PRIMARY_WEAPONS = {
    "ak-47", "m4a4", "m4a1-s", "m4a1", "awp", "ssg 08", "mac-10", "mp9",
    "mp7", "pp-bizon", "galil ar", "negev", "famas", "aug", "sg 553",
    "g3sg1", "scar-20", "ump-45", "p90", "mp5-sd", "nova", "xm1014",
    "mag-7", "sawed-off",
}
PISTOL_WEAPONS = {
    "usp-s", "glock-18", "p2000", "tec-9", "desert eagle", "five-seven",
    "dual berettas", "p250", "cz75-auto", "r8 revolver",
}
GRENADE_HURT_KEYWORDS = ("hegrenade", "inferno", "molotov", "incendiary", "flashbang", "decoy")


def normalize_map_name(raw: Any) -> str:
    if raw is None:
        return ""
    name = str(raw).strip().strip('"\' ').strip().lower()
    name = name.replace("\\", "/")
    for prefix in ("workshop/", "maps/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    for suffix in (".dem", ".bsp"):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
    return name.strip().strip("/")


def load_map_configs() -> dict[str, dict[str, Any]]:
    with MAPS_CONFIG_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and isinstance(data.get("maps"), dict):
        data = data["maps"]
    return data


def get_map_config(map_name: str) -> dict[str, Any] | None:
    name = normalize_map_name(map_name)
    return load_map_configs().get(name)


def world_to_radar(x: float, y: float, map_cfg: dict[str, Any]) -> tuple[float, float]:
    """Convert world coordinates to native radar image pixels."""
    pos_x = float(map_cfg["pos_x"])
    pos_y = float(map_cfg["pos_y"])
    scale = float(map_cfg["scale"])
    if scale == 0:
        raise ValueError("map scale cannot be zero")
    return ((float(x) - pos_x) / scale, (pos_y - float(y)) / scale)


def _text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _sid(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text


def _inventory_items(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set, np.ndarray, pd.Series)):
        return [_text(item) for item in raw if _text(item)]
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() == "nan":
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = ast.literal_eval(text)
                if isinstance(parsed, (list, tuple, set)):
                    return [_text(item) for item in parsed if _text(item)]
            except (ValueError, SyntaxError):
                pass
        return [text]
    return []


def _classify_inventory(raw: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "primary": "",
        "secondary": "",
        "smoke": 0,
        "flash": 0,
        "he": 0,
        "fire": 0,
        "decoy": 0,
        "c4": 0,
    }
    for item in _inventory_items(raw):
        low = item.lower()
        if low in PRIMARY_WEAPONS:
            if not result["primary"]:
                result["primary"] = item
            continue
        if low in PISTOL_WEAPONS:
            if not result["secondary"]:
                result["secondary"] = item
            continue
        if "smoke" in low:
            result["smoke"] += 1
        elif "flash" in low:
            result["flash"] += 1
        elif "high explosive" in low or low in ("hegrenade", "he grenade"):
            result["he"] += 1
        elif "incendiary" in low or "molotov" in low:
            result["fire"] += 1
        elif "decoy" in low:
            result["decoy"] += 1
        elif low.startswith("c4"):
            result["c4"] = 1
    return result


def _grenade_type(raw: Any) -> str:
    low = _text(raw).lower()
    if not low:
        return ""
    if "smoke" in low:
        return "smoke"
    if "flash" in low:
        return "flash"
    if "incendiary" in low or "molotov" in low:
        return "fire"
    if "hegrenade" in low or "he grenade" in low:
        return "he"
    if "decoy" in low:
        return "decoy"
    return ""


def _event_radar_xy(row: Any, map_cfg: dict[str, Any]) -> tuple[float | None, float | None]:
    try:
        x = float(row.get("x"))
        y = float(row.get("y"))
    except (TypeError, ValueError):
        return None, None
    try:
        px, py = world_to_radar(x, y, map_cfg)
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(px) or not math.isfinite(py):
        return None, None
    return round(px, 2), round(py, 2)


def _safe_event(dp: demoparser2.DemoParser, name: str) -> pd.DataFrame:
    try:
        df = dp.parse_event(name)
        if df is None:
            return pd.DataFrame()
        if isinstance(df, pd.DataFrame):
            return df
        if isinstance(df, list) and not df:
            return pd.DataFrame()
        return pd.DataFrame(df)
    except Exception:
        return pd.DataFrame()


def _infer_tickrate(dp: demoparser2.DemoParser, start_tick: int) -> int:
    """CS2 competitive is usually 64 tick, but read game_time to be sure."""
    try:
        a = int(start_tick)
        b = a + 100
        df = dp.parse_ticks(["game_time"], ticks=[a, b])
        if df is not None and len(df):
            grouped = df.groupby("tick")["game_time"].first()
            if a in grouped.index and b in grouped.index:
                dt = float(grouped.loc[b] - grouped.loc[a])
                if dt > 0:
                    rate = 100.0 / dt
                    if 20 <= rate <= 256:
                        return int(round(rate))
    except Exception:
        pass
    return 64


def _round_definitions(dp: demoparser2.DemoParser, ticks: pd.DataFrame) -> list[dict[str, Any]]:
    if ticks.empty:
        raise ValueError("demo 中没有读到任何 tick 数据")

    max_tick = int(ticks["tick"].max())

    starts = _safe_event(dp, "round_start")
    if starts.empty:
        starts = _safe_event(dp, "round_prestart")
    if starts.empty or "tick" not in starts.columns:
        raise ValueError("demo 中没有找到回合开始事件")

    starts = starts.copy()
    starts["tick"] = pd.to_numeric(starts["tick"], errors="coerce")
    starts = starts.dropna(subset=["tick"]).sort_values("tick").reset_index(drop=True)
    if starts.empty:
        raise ValueError("demo 中的回合开始事件没有有效 tick")

    ends = _safe_event(dp, "round_end")
    ends_list: list[dict[str, Any]] = []
    if not ends.empty and "tick" in ends.columns:
        for _, row in ends.iterrows():
            try:
                tick = int(row["tick"])
            except (TypeError, ValueError):
                continue
            ends_list.append(
                {
                    "tick": tick,
                    "winner": _text(row.get("winner")),
                    "reason": _text(row.get("reason")),
                }
            )
    ends_list.sort(key=lambda item: item["tick"])

    freeze = _safe_event(dp, "round_freeze_end")
    freeze_ticks: list[int] = []
    if not freeze.empty and "tick" in freeze.columns:
        freeze_ticks = sorted(int(t) for t in freeze["tick"].dropna().tolist())

    # Some pro demos start with a knife/pre-match round that has no freeze_end
    # and a duplicate round number. Keep only starts that have a freeze_end
    # before the next start; fall back to all starts if freeze data is absent.
    if freeze_ticks and len(starts) > 1:
        kept_rows = []
        for index, row in starts.iterrows():
            start_tick = int(row["tick"])
            next_start = int(starts.iloc[index + 1]["tick"]) if index + 1 < len(starts) else max_tick + 1
            if any(start_tick <= freeze_tick < next_start for freeze_tick in freeze_ticks):
                kept_rows.append(row)
        if kept_rows:
            starts = pd.DataFrame(kept_rows).reset_index(drop=True)

    round_defs: list[dict[str, Any]] = []
    end_index = 0
    for index, row in starts.iterrows():
        start_tick = int(row["tick"])
        next_start = int(starts.iloc[index + 1]["tick"]) if index + 1 < len(starts) else max_tick + 1

        while end_index < len(ends_list) and ends_list[end_index]["tick"] < start_tick:
            end_index += 1

        if end_index < len(ends_list):
            end_info = ends_list[end_index]
            end_index += 1
            end_tick = end_info["tick"]
            winner = end_info["winner"]
            reason = end_info["reason"]
        else:
            end_tick = max(start_tick, next_start - 1)
            winner = ""
            reason = ""

        if end_tick < start_tick:
            end_tick = start_tick
        freeze_end_tick = next((t for t in freeze_ticks if start_tick <= t <= end_tick), start_tick)
        round_defs.append(
            {
                "round": len(round_defs) + 1,
                "start_tick": start_tick,
                "end_tick": end_tick,
                "freeze_end_tick": freeze_end_tick,
                "winner": winner,
                "reason": reason,
            }
        )
    return round_defs

def _collect_player_meta(ticks: pd.DataFrame) -> tuple[dict[str, str], dict[str, int], list[str]]:
    names: dict[str, str] = {}
    if "name" in ticks.columns:
        valid = ticks[ticks["name"].notna() & (ticks["name"].astype(str).str.strip() != "")]
        for sid, name in valid.groupby("sid")["name"].last().items():
            names[str(sid)] = _text(name)

    first_team: dict[str, int] = {}
    for sid, team in ticks.groupby("sid")["team_num"].first().items():
        try:
            if not pd.isna(team):
                first_team[str(sid)] = int(team)
        except (TypeError, ValueError):
            pass

    order: list[str] = []
    seen: set[str] = set()
    for sid in ticks["sid"].astype(str).unique().tolist():
        if sid not in seen:
            seen.add(sid)
            order.append(sid)
    return names, first_team, order


def _make_sid_rows(df_round: pd.DataFrame) -> dict[str, pd.DataFrame]:
    if df_round.empty:
        return {}
    return {
        str(sid): group[["tick", "X", "Y"]].sort_values("tick")
        for sid, group in df_round.groupby("sid", sort=False)
    }


def _lookup_position(
    sid_rows: dict[str, pd.DataFrame],
    sid: str,
    tick: int,
    map_cfg: dict[str, Any],
) -> tuple[float | None, float | None]:
    rows = sid_rows.get(str(sid))
    if rows is None or rows.empty:
        return None, None
    exact = rows[rows["tick"] == tick]
    if len(exact):
        row = exact.iloc[0]
    else:
        nearest_index = (rows["tick"] - tick).abs().idxmin()
        row = rows.loc[nearest_index]
    try:
        px, py = world_to_radar(float(row["X"]), float(row["Y"]), map_cfg)
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(px) or not math.isfinite(py):
        return None, None
    return round(px, 2), round(py, 2)


def _infer_site(raw_site: Any, px: float | None, py: float | None) -> str:
    if px is not None and py is not None:
        return min(
            SITE_CENTERS,
            key=lambda letter: (px - SITE_CENTERS[letter][0]) ** 2 + (py - SITE_CENTERS[letter][1]) ** 2,
        )
    try:
        code = int(raw_site)
        if code in SITE_CODE_MAP:
            return SITE_CODE_MAP[code]
    except (TypeError, ValueError):
        pass
    text = _text(raw_site).upper()
    return text if text in ("A", "B") else "?"


def _build_frames(
    df_round: pd.DataFrame,
    start_tick: int,
    tickrate: int,
    map_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    if df_round.empty:
        return []

    unique_ticks = np.sort(df_round["tick"].unique())
    if len(unique_ticks) == 0:
        return []
    step = max(1, int(round(tickrate / SAMPLE_HZ)))
    sample_ticks = [int(t) for t in unique_ticks[::step]]
    if sample_ticks[-1] != int(unique_ticks[-1]):
        sample_ticks.append(int(unique_ticks[-1]))

    sample_set = set(sample_ticks)
    sampled = df_round[df_round["tick"].isin(sample_set)]
    columns = [
        "tick", "sid", "X", "Y", "health", "is_alive", "yaw", "team_num",
        "money", "armor", "has_helmet", "has_defuser", "inventory",
    ]
    for column in columns:
        if column not in sampled.columns:
            sampled = sampled.copy()
            sampled[column] = 0 if column != "inventory" else None
    by_tick: dict[int, dict[str, list[Any]]] = {}

    for row in sampled[columns].itertuples(index=False, name=None):
        (
            tick, sid, x, y, health, alive, yaw, team, money, armor,
            helmet, defuser, inventory,
        ) = row
        sid_text = str(sid)
        if not sid_text:
            continue
        try:
            px, py = world_to_radar(float(x), float(y), map_cfg)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(px) or not math.isfinite(py):
            continue
        try:
            hp = int(health) if not pd.isna(health) else 0
        except (TypeError, ValueError):
            hp = 0
        try:
            direction = round(float(yaw), 1) if not pd.isna(yaw) else 0.0
        except (TypeError, ValueError):
            direction = 0.0
        try:
            team_num = int(team) if not pd.isna(team) else 0
        except (TypeError, ValueError):
            team_num = 0
        try:
            money_value = int(money) if not pd.isna(money) else 0
        except (TypeError, ValueError):
            money_value = 0
        try:
            armor_value = int(armor) if not pd.isna(armor) else 0
        except (TypeError, ValueError):
            armor_value = 0
        helmet_value = 1 if (not pd.isna(helmet) and bool(helmet)) else 0
        defuser_value = 1 if (not pd.isna(defuser) and bool(defuser)) else 0
        inv = _classify_inventory(inventory)
        state = [
            round(px, 2),
            round(py, 2),
            1 if (not pd.isna(alive) and bool(alive)) else 0,
            hp,
            direction,
            team_num,
            money_value,
            armor_value,
            helmet_value,
            defuser_value,
            inv["primary"],
            inv["secondary"],
            inv["smoke"],
            inv["flash"],
            inv["he"],
            inv["fire"],
            inv["decoy"],
            inv["c4"],
        ]
        by_tick.setdefault(int(tick), {})[sid_text] = state

    frames: list[dict[str, Any]] = []
    for tick in sample_ticks:
        players = by_tick.get(tick)
        if not players:
            continue
        frames.append(
            {
                "t": round((tick - start_tick) / tickrate, 3),
                "p": players,
            }
        )
    return frames

def _collect_events(
    tickrate: int,
    start_tick: int,
    end_tick: int,
    winner: str,
    reason: str,
    sid_rows: dict[str, pd.DataFrame],
    names: dict[str, str],
    map_cfg: dict[str, Any],
    event_dfs: dict[str, pd.DataFrame],
) -> list[dict[str, Any]]:
    raw_events: list[tuple[str, int, Any]] = []

    deaths = event_dfs.get("player_death", pd.DataFrame())
    if not deaths.empty and "tick" in deaths.columns:
        mask = (deaths["tick"] >= start_tick) & (deaths["tick"] <= end_tick)
        for _, row in deaths.loc[mask].iterrows():
            try:
                raw_events.append(("kill", int(row["tick"]), row))
            except (TypeError, ValueError):
                continue

    for event_name in ("bomb_planted", "bomb_defused", "bomb_exploded"):
        frame = event_dfs.get(event_name, pd.DataFrame())
        if frame.empty or "tick" not in frame.columns:
            continue
        mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
        for _, row in frame.loc[mask].iterrows():
            try:
                raw_events.append((event_name, int(row["tick"]), row))
            except (TypeError, ValueError):
                continue

    raw_events.sort(key=lambda item: (item[1], item[0]))
    events: list[dict[str, Any]] = []
    last_plant: tuple[float | None, float | None, str] | None = None

    for kind, tick, row in raw_events:
        base = {"tick": tick, "t": round((tick - start_tick) / tickrate, 3)}
        if kind == "kill":
            victim_sid = _sid(row.get("user_steamid"))
            attacker_sid = _sid(row.get("attacker_steamid"))
            victim_name = names.get(victim_sid) or _text(row.get("user_name")) or "未知玩家"
            attacker_name = names.get(attacker_sid) or _text(row.get("attacker_name"))
            vx, vy = _lookup_position(sid_rows, victim_sid, tick, map_cfg)
            if vx is None:
                vx, vy = _lookup_position(sid_rows, attacker_sid, tick, map_cfg)
            headshot = bool(row.get("headshot")) if not pd.isna(row.get("headshot")) else False
            weapon = _text(row.get("weapon"))
            if attacker_name and attacker_sid != victim_sid:
                label = f"{attacker_name} 击杀 {victim_name}"
            else:
                label = f"{victim_name} 阵亡"
            if headshot:
                label += "（爆头）"
            detail_parts = [part for part in (weapon, "爆头" if headshot else "") if part]
            events.append(
                {
                    **base,
                    "type": "kill",
                    "x": vx,
                    "y": vy,
                    "label": label,
                    "detail": " · ".join(detail_parts),
                    "victim": victim_name,
                    "attacker": attacker_name,
                    "weapon": weapon,
                    "headshot": headshot,
                }
            )
        elif kind == "bomb_planted":
            player_sid = _sid(row.get("user_steamid"))
            player_name = names.get(player_sid) or _text(row.get("user_name")) or "未知玩家"
            px, py = _lookup_position(sid_rows, player_sid, tick, map_cfg)
            site = _infer_site(row.get("site"), px, py)
            last_plant = (px, py, site)
            site_label = f"{site} 点" if site in ("A", "B") else "未知包点"
            events.append(
                {
                    **base,
                    "type": "bomb_planted",
                    "x": px,
                    "y": py,
                    "label": f"下包 · {site_label}",
                    "detail": player_name,
                    "site": site,
                }
            )
        elif kind == "bomb_defused":
            player_sid = _sid(row.get("user_steamid"))
            player_name = names.get(player_sid) or _text(row.get("user_name")) or "未知玩家"
            px, py = _lookup_position(sid_rows, player_sid, tick, map_cfg)
            site = _infer_site(row.get("site"), px, py)
            if px is None and last_plant is not None:
                px, py = last_plant[0], last_plant[1]
                if site == "?":
                    site = last_plant[2]
            site_label = f"{site} 点" if site in ("A", "B") else "未知包点"
            events.append(
                {
                    **base,
                    "type": "bomb_defused",
                    "x": px,
                    "y": py,
                    "label": f"拆包 · {site_label}",
                    "detail": player_name,
                    "site": site,
                }
            )
        elif kind == "bomb_exploded":
            site = _infer_site(row.get("site"), None, None)
            if last_plant is not None:
                px, py, plant_site = last_plant
                if site == "?":
                    site = plant_site
            else:
                px, py = SITE_CENTERS.get(site, (None, None))
            site_label = f"{site} 点" if site in ("A", "B") else "未知包点"
            events.append(
                {
                    **base,
                    "type": "bomb_exploded",
                    "x": px,
                    "y": py,
                    "label": f"炸弹爆炸 · {site_label}",
                    "detail": "",
                    "site": site,
                }
            )

    events.append(
        {
            "tick": end_tick,
            "t": round((end_tick - start_tick) / tickrate, 3),
            "type": "round_end",
            "x": None,
            "y": None,
            "label": f"回合结束 · {winner or '?'} 获胜",
            "detail": reason,
        }
    )
    events.sort(key=lambda event: (event["tick"], 1 if event["type"] == "round_end" else 0))
    return events


def _collect_fires(
    event_dfs: dict[str, pd.DataFrame],
    tickrate: int,
    start_tick: int,
    end_tick: int,
    sid_rows: dict[str, pd.DataFrame],
    map_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    frame = event_dfs.get("fire_bullets", pd.DataFrame())
    if frame.empty or "tick" not in frame.columns:
        return []
    mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
    rows = frame.loc[mask].sort_values("tick")
    bursts: list[dict[str, Any]] = []
    last_by_sid: dict[str, dict[str, Any]] = {}
    for _, row in rows.iterrows():
        sid = _sid(row.get("user_steamid"))
        if not sid:
            continue
        try:
            tick = int(row["tick"])
            angle = float(row.get("angles_y"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(angle):
            continue
        px, py = _lookup_position(sid_rows, sid, tick, map_cfg)
        if px is None or py is None:
            continue
        t = round((tick - start_tick) / tickrate, 3)
        current = last_by_sid.get(sid)
        if current is not None and (tick - current["_last_tick"]) <= FIRE_GAP_TICKS and (tick - current["_start_tick"]) <= FIRE_MAX_TICKS:
            current["e"] = t
            current["angle"] = round(angle, 1)
            current["_last_tick"] = tick
            continue
        burst = {
            "t": t,
            "e": t,
            "sid": sid,
            "angle": round(angle, 1),
            "x": px,
            "y": py,
            "_start_tick": tick,
            "_last_tick": tick,
        }
        bursts.append(burst)
        last_by_sid[sid] = burst

    result = [{key: value for key, value in burst.items() if not key.startswith("_")} for burst in bursts]
    result.sort(key=lambda item: (item["t"], item["sid"]))
    return result


def _collect_c4(
    event_dfs: dict[str, pd.DataFrame],
    tickrate: int,
    start_tick: int,
    end_tick: int,
    sid_rows: dict[str, pd.DataFrame],
    map_cfg: dict[str, Any],
    frames: list[dict[str, Any]],
) -> dict[str, Any]:
    initial_carrier: str | None = None
    for frame in frames[:12]:
        for sid, player_state in frame.get("p", {}).items():
            if len(player_state) > 17 and player_state[17]:
                initial_carrier = sid
                break
        if initial_carrier:
            break

    kinds = (
        ("bomb_dropped", "dropped", 0),
        ("bomb_pickup", "carried", 1),
        ("bomb_planted", "planted", 2),
        ("bomb_defused", "defused", 3),
        ("bomb_exploded", "exploded", 4),
    )
    raw: list[dict[str, Any]] = []
    last_plant: tuple[float | None, float | None, str] | None = None
    for event_name, state_name, order in kinds:
        frame = event_dfs.get(event_name, pd.DataFrame())
        if frame.empty or "tick" not in frame.columns:
            continue
        mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
        rows = frame.loc[mask].sort_values("tick")
        for _, row in rows.iterrows():
            try:
                tick = int(row["tick"])
            except (TypeError, ValueError):
                continue
            sid = _sid(row.get("user_steamid"))
            px, py = _lookup_position(sid_rows, sid, tick, map_cfg) if sid else (None, None)
            site = ""
            if state_name == "planted":
                site = _infer_site(row.get("site"), px, py)
                last_plant = (px, py, site)
            elif state_name == "defused":
                site = _infer_site(row.get("site"), px, py)
                if (px is None or py is None) and last_plant is not None:
                    px, py = last_plant[0], last_plant[1]
                    if site == "?":
                        site = last_plant[2]
            elif state_name == "exploded":
                site = _infer_site(row.get("site"), None, None)
                if last_plant is not None:
                    px, py, plant_site = last_plant
                    if site == "?":
                        site = plant_site
                else:
                    site = site if site in ("A", "B") else "?"
                    px, py = SITE_CENTERS.get(site, (None, None))
            raw.append(
                {
                    "tick": tick,
                    "t": round((tick - start_tick) / tickrate, 3),
                    "state": state_name,
                    "sid": sid,
                    "x": px,
                    "y": py,
                    "site": site,
                    "_order": order,
                }
            )

    raw.sort(key=lambda item: (item["tick"], item["_order"]))
    events = [{key: value for key, value in item.items() if not key.startswith("_")} for item in raw]
    return {"initial_carrier": initial_carrier, "events": events}


def _collect_grenades(
    grenade_df: pd.DataFrame,
    tickrate: int,
    start_tick: int,
    end_tick: int,
    map_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    if grenade_df is None or grenade_df.empty or "tick" not in grenade_df.columns:
        return []
    mask = (grenade_df["tick"] >= start_tick) & (grenade_df["tick"] <= end_tick)
    df_round = grenade_df.loc[mask]
    if df_round.empty:
        return []
    result: list[dict[str, Any]] = []
    for entity_id, group in df_round.groupby("grenade_entity_id", sort=False):
        gtype = ""
        for raw_type in group["grenade_type"].tolist():
            gtype = _grenade_type(raw_type)
            if gtype:
                break
        if not gtype:
            continue
        sid = ""
        if "steamid" in group.columns:
            for raw_sid in group["steamid"].tolist():
                sid = _sid(raw_sid)
                if sid:
                    break
        points: list[tuple[int, float, float, float]] = []
        for tick, x, y in group[["tick", "x", "y"]].itertuples(index=False, name=None):
            if pd.isna(x) or pd.isna(y):
                continue
            try:
                px, py = world_to_radar(float(x), float(y), map_cfg)
                tick_int = int(tick)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(px) or not math.isfinite(py):
                continue
            points.append((tick_int, round((tick_int - start_tick) / tickrate, 2), round(px, 1), round(py, 1)))
        if len(points) < 2:
            continue
        if len(points) > MAX_GRENADE_POINTS:
            indices = np.linspace(0, len(points) - 1, MAX_GRENADE_POINTS).astype(int)
            points = [points[int(index)] for index in indices]
        result.append(
            {
                "id": str(entity_id),
                "type": gtype,
                "sid": sid,
                "points": [[t, px, py] for _, t, px, py in points],
            }
        )
    result.sort(key=lambda item: item["points"][0][0] if item["points"] else 0.0)
    return result


def _collect_effects(
    event_dfs: dict[str, pd.DataFrame],
    tickrate: int,
    start_tick: int,
    end_tick: int,
    map_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    def filtered(name: str) -> list[dict[str, Any]]:
        frame = event_dfs.get(name, pd.DataFrame())
        if frame.empty or "tick" not in frame.columns:
            return []
        mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
        return frame.loc[mask].sort_values("tick").to_dict("records")

    def tick_value(row: Any) -> int | None:
        try:
            return int(row["tick"])
        except (KeyError, TypeError, ValueError):
            return None

    def relative(tick: int) -> float:
        return round((tick - start_tick) / tickrate, 3)

    effects: list[dict[str, Any]] = []
    paired = (
        ("smoke", "smokegrenade_detonate", "smokegrenade_expired", 18.0),
        ("fire", "inferno_startburn", "inferno_expire", 7.0),
        ("decoy", "decoy_started", "decoy_detonate", 2.0),
    )
    for effect_type, start_name, end_name, fallback_duration in paired:
        starts = filtered(start_name)
        ends = filtered(end_name)
        ends_by_entity: dict[str, list[int]] = {}
        for row in ends:
            tick = tick_value(row)
            if tick is None:
                continue
            ends_by_entity.setdefault(_text(row.get("entityid")), []).append(tick)
        for row in starts:
            tick = tick_value(row)
            if tick is None:
                continue
            px, py = _event_radar_xy(row, map_cfg)
            t = relative(tick)
            entity_id = _text(row.get("entityid"))
            pair_end_tick = next(
                (end for end in sorted(ends_by_entity.get(entity_id, [])) if end >= tick),
                None,
            )
            end_t = relative(pair_end_tick) if pair_end_tick is not None else round(t + fallback_duration, 3)
            effects.append(
                {
                    "type": effect_type,
                    "t": t,
                    "end": end_t,
                    "x": px,
                    "y": py,
                    "sid": _sid(row.get("user_steamid")),
                    "entityid": entity_id,
                }
            )

    instant = (
        ("flash", "flashbang_detonate", 0.9),
        ("he", "hegrenade_detonate", 1.1),
    )
    for effect_type, event_name, duration in instant:
        for row in filtered(event_name):
            tick = tick_value(row)
            if tick is None:
                continue
            px, py = _event_radar_xy(row, map_cfg)
            t = relative(tick)
            effects.append(
                {
                    "type": effect_type,
                    "t": t,
                    "end": round(t + duration, 3),
                    "x": px,
                    "y": py,
                    "sid": _sid(row.get("user_steamid")),
                    "entityid": _text(row.get("entityid")),
                }
            )

    effects.sort(key=lambda item: (item["t"], item["type"]))
    return effects


def _collect_victims(
    event_dfs: dict[str, pd.DataFrame],
    tickrate: int,
    start_tick: int,
    end_tick: int,
    sid_rows: dict[str, pd.DataFrame],
    map_cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    blind: list[dict[str, Any]] = []
    frame = event_dfs.get("player_blind", pd.DataFrame())
    if not frame.empty and "tick" in frame.columns:
        mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
        for _, row in frame.loc[mask].sort_values("tick").iterrows():
            try:
                tick = int(row["tick"])
            except (TypeError, ValueError):
                continue
            sid = _sid(row.get("user_steamid"))
            px, py = _lookup_position(sid_rows, sid, tick, map_cfg) if sid else (None, None)
            try:
                duration = float(row.get("blind_duration"))
            except (TypeError, ValueError):
                duration = 0.8
            if not math.isfinite(duration) or duration < 0.05:
                continue
            blind.append(
                {
                    "t": round((tick - start_tick) / tickrate, 3),
                    "sid": sid,
                    "x": px,
                    "y": py,
                    "attacker": _sid(row.get("attacker_steamid")),
                    "duration": round(duration, 2),
                    "entityid": _text(row.get("entityid")),
                }
            )

    hurts: list[dict[str, Any]] = []
    frame = event_dfs.get("player_hurt", pd.DataFrame())
    if not frame.empty and "tick" in frame.columns:
        mask = (frame["tick"] >= start_tick) & (frame["tick"] <= end_tick)
        for _, row in frame.loc[mask].sort_values("tick").iterrows():
            weapon = _text(row.get("weapon")).lower()
            if not any(keyword in weapon for keyword in GRENADE_HURT_KEYWORDS):
                continue
            try:
                tick = int(row["tick"])
            except (TypeError, ValueError):
                continue
            sid = _sid(row.get("user_steamid"))
            px, py = _lookup_position(sid_rows, sid, tick, map_cfg) if sid else (None, None)
            try:
                damage = int(row.get("dmg_health")) if not pd.isna(row.get("dmg_health")) else 0
            except (TypeError, ValueError):
                damage = 0
            hurts.append(
                {
                    "t": round((tick - start_tick) / tickrate, 3),
                    "sid": sid,
                    "x": px,
                    "y": py,
                    "attacker": _sid(row.get("attacker_steamid")),
                    "weapon": weapon,
                    "dmg": damage,
                }
            )

    blind.sort(key=lambda item: item["t"])
    hurts.sort(key=lambda item: item["t"])
    return blind, hurts


def _apply_loss_bonus(rounds: dict[int, dict[str, Any]]) -> None:
    """Attach per-round loss-bonus state (CS2 MR12 calibration).

    Reconstructed from round winners and validated against the sample demo's
    actual money jumps: first loss / each half starts at $1900, a loss raises
    the tier by one (max $3400), a win lowers it by two tiers, and a T-side
    loss after planting adds the $600 plant bonus.
    """
    ct_pips = LOSS_BONUS_START_PIPS
    t_pips = LOSS_BONUS_START_PIPS

    for round_no in sorted(rounds):
        payload = rounds[round_no]
        if round_no in (1, 13):
            ct_pips = LOSS_BONUS_START_PIPS
            t_pips = LOSS_BONUS_START_PIPS

        ct_before = ct_pips
        t_before = t_pips
        ct_preview = LOSS_BONUS_BASE + LOSS_BONUS_STEP * ct_before
        t_preview = LOSS_BONUS_BASE + LOSS_BONUS_STEP * t_before
        planted = any(
            str(event.get("state") or "") == "planted"
            for event in (payload.get("c4") or {}).get("events", [])
        )
        winner = str(payload.get("winner") or "")

        ct_won = winner == "CT"
        t_won = winner == "T"
        if ct_won:
            ct_actual = 0
            ct_after = max(0, ct_before - 2)
            t_actual = t_preview + (PLANT_LOSS_BONUS if planted else 0)
            t_after = min(LOSS_BONUS_MAX_PIPS, t_before + 1)
        elif t_won:
            ct_actual = ct_preview
            ct_after = min(LOSS_BONUS_MAX_PIPS, ct_before + 1)
            t_actual = 0
            t_after = max(0, t_before - 2)
        else:
            ct_actual = None
            t_actual = None
            ct_after = ct_before
            t_after = t_before
            ct_won = False
            t_won = False

        ct_pips = ct_after
        t_pips = t_after
        payload["loss_bonus"] = {
            "plant_bonus": PLANT_LOSS_BONUS,
            "planted": planted,
            "ct": {
                "before": ct_before,
                "preview": ct_preview,
                "preview_with_plant": ct_preview,
                "actual": ct_actual,
                "after": ct_after,
                "won": ct_won,
            },
            "t": {
                "before": t_before,
                "preview": t_preview,
                "preview_with_plant": t_preview + PLANT_LOSS_BONUS,
                "actual": t_actual,
                "after": t_after,
                "won": t_won,
            },
        }


def analyze_demo(demo_path: str | Path, map_name: str | None = None) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    """Parse a demo and return (manifest, {round_number: round_payload})."""
    demo_path = Path(demo_path)
    dp = demoparser2.DemoParser(str(demo_path))
    header = dp.parse_header()
    actual_map = normalize_map_name(header.get("map_name") or map_name or "")
    map_cfg = get_map_config(actual_map)
    if map_cfg is None:
        raise ValueError(f"地图 {actual_map or '未知'} 尚未配置，当前仅支持 de_dust2")

    ticks = dp.parse_ticks(
        [
            "X", "Y", "Z", "health", "team_num", "is_alive", "name", "steamid",
            "yaw", "armor", "inventory", "has_defuser", "has_helmet", MONEY_PROP,
        ]
    )
    if ticks is None or ticks.empty:
        raise ValueError("demo 中没有读到玩家位置数据")

    ticks = ticks.copy()
    ticks["tick"] = ticks["tick"].astype(int)
    ticks["steamid"] = ticks["steamid"].astype(str)
    ticks["sid"] = ticks["steamid"].astype(str)
    if MONEY_PROP in ticks.columns:
        ticks = ticks.rename(columns={MONEY_PROP: "money"})
    elif "money" not in ticks.columns:
        ticks["money"] = 0
    if "name" in ticks.columns:
        ticks["name"] = ticks["name"].astype("string").str.strip()

    round_defs = _round_definitions(dp, ticks)
    tickrate = _infer_tickrate(dp, round_defs[0]["start_tick"])

    names, first_team, player_order = _collect_player_meta(ticks)
    players = [
        {
            "steamid": sid,
            "name": names.get(sid) or f"玩家 {sid[-4:]}",
            "first_team": first_team.get(sid, 0),
        }
        for sid in player_order
    ]

    event_names = (
        "player_death",
        "bomb_planted",
        "bomb_defused",
        "bomb_exploded",
        "bomb_dropped",
        "bomb_pickup",
        "fire_bullets",
        "smokegrenade_detonate",
        "smokegrenade_expired",
        "flashbang_detonate",
        "hegrenade_detonate",
        "inferno_startburn",
        "inferno_expire",
        "decoy_started",
        "decoy_detonate",
        "player_blind",
        "player_hurt",
    )
    event_dfs = {name: _safe_event(dp, name) for name in event_names}
    try:
        grenade_df = dp.parse_grenades()
        if grenade_df is None:
            grenade_df = pd.DataFrame()
    except Exception:
        grenade_df = pd.DataFrame()

    rounds: dict[int, dict[str, Any]] = {}
    round_summaries: list[dict[str, Any]] = []

    for rinfo in round_defs:
        round_no = rinfo["round"]
        start_tick = rinfo["start_tick"]
        end_tick = rinfo["end_tick"]
        duration = round((end_tick - start_tick) / tickrate, 3)

        df_round = ticks[(ticks["tick"] >= start_tick) & (ticks["tick"] <= end_tick)]
        sid_rows = _make_sid_rows(df_round)
        frames = _build_frames(df_round, start_tick, tickrate, map_cfg)
        events = _collect_events(
            tickrate=tickrate,
            start_tick=start_tick,
            end_tick=end_tick,
            winner=rinfo["winner"],
            reason=rinfo["reason"],
            sid_rows=sid_rows,
            names=names,
            map_cfg=map_cfg,
            event_dfs=event_dfs,
        )
        fires = _collect_fires(event_dfs, tickrate, start_tick, end_tick, sid_rows, map_cfg)
        c4 = _collect_c4(event_dfs, tickrate, start_tick, end_tick, sid_rows, map_cfg, frames)
        grenades = _collect_grenades(grenade_df, tickrate, start_tick, end_tick, map_cfg)
        effects = _collect_effects(event_dfs, tickrate, start_tick, end_tick, map_cfg)
        blind, hurts = _collect_victims(event_dfs, tickrate, start_tick, end_tick, sid_rows, map_cfg)

        rounds[round_no] = {
            "round": round_no,
            "start_tick": start_tick,
            "end_tick": end_tick,
            "freeze_end_tick": rinfo["freeze_end_tick"],
            "tickrate": tickrate,
            "duration": duration,
            "winner": rinfo["winner"],
            "reason": rinfo["reason"],
            "frames": frames,
            "events": events,
            "fires": fires,
            "c4": c4,
            "grenades": grenades,
            "effects": effects,
            "blind": blind,
            "hurts": hurts,
        }
        round_summaries.append(
            {
                "round": round_no,
                "start_tick": start_tick,
                "end_tick": end_tick,
                "duration": duration,
                "winner": rinfo["winner"],
                "reason": rinfo["reason"],
            }
        )

    _apply_loss_bonus(rounds)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "map": actual_map,
        "map_config": {
            **map_cfg,
            "radar_url": f"/assets/maps/{map_cfg['radar_file']}",
        },
        "server_name": _text(header.get("server_name")),
        "client_name": _text(header.get("client_name")),
        "demo_version_name": _text(header.get("demo_version_name")),
        "patch_version": _text(header.get("patch_version")),
        "tickrate": tickrate,
        "sample_hz": SAMPLE_HZ,
        "round_count": len(round_summaries),
        "rounds": round_summaries,
        "players": players,
        "features": ["map2d"],
        "capabilities": ["orientation", "fires", "hud", "c4", "grenades", "loss_bonus"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return manifest, rounds
