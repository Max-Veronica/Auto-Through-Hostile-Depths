"""把底层逐帧轮询翻译成玩家看得懂的节点战报。

事件文件（events.jsonl）保留全部技术细节；这里只负责命令行展示：
不打印“等待画面稳定/等待素材详情”等内部动作，而是攒每个节点发生的
购买、刷新、升星/买经验、上阵换人、装备与胜负，在进入下一节点时打印
一句总结，并在结束时给出整局回顾。它只读动作/账本事实，不改变决策。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .blessings import ability_lock_from_text, risk_note


@dataclass
class NodeStory:
    node: str
    start_gold: int | None = None
    end_gold: int | None = None
    start_level: int | None = None
    end_level: int | None = None
    purchases: Counter[str] = field(default_factory=Counter)
    refresh: Counter[str] = field(default_factory=Counter)
    xp_bought: int = 0
    equipped: list[str] = field(default_factory=list)
    blessing_refreshes: int = 0
    blessings: list[str] = field(default_factory=list)
    deployed: int = 0
    sold: int = 0
    choices: list[str] = field(default_factory=list)
    victory: bool = False
    defeat: bool = False
    meaningful: bool = False

    def note_state(self, led: Any) -> None:
        gold = getattr(led, "gold", None)
        level = getattr(led, "level", None)
        if gold is not None:
            if self.start_gold is None:
                self.start_gold = int(gold)
            self.end_gold = int(gold)
        if level is not None:
            if self.start_level is None:
                self.start_level = int(level)
            self.end_level = int(level)

    def line(self) -> str:
        parts: list[str] = []
        if self.purchases:
            parts.append("买入 " + "、".join(
                f"{name}×{n}" if n > 1 else name for name, n in self.purchases.items()
            ))
        if self.xp_bought:
            parts.append(f"买经验×{self.xp_bought}")
        if self.refresh:
            names = {"limited": "限定", "free": "免费", "paid": "付费"}
            parts.append("刷新 " + "、".join(
                f"{names.get(k, k)}×{n}" for k, n in self.refresh.items()
            ))
        if self.equipped:
            parts.append("装备 " + "、".join(self.equipped))
        if self.blessings or self.blessing_refreshes:
            btxt = ""
            if self.blessings:
                btxt = "祝福 " + "、".join(self.blessings)
            if self.blessing_refreshes:
                btxt += ("；" if btxt else "") + f"刷新祝福×{self.blessing_refreshes}"
            parts.append(btxt)
        if self.deployed:
            parts.append(f"上阵/换人×{self.deployed}")
        if self.sold:
            parts.append(f"出售冗余×{self.sold}")
        if self.choices:
            # 同一场事件常有多段对白/多次点击；按发生顺序合并重复项，
            # 避免一行变成“偶见稀客；偶见稀客；偶见稀客…”。
            counts = Counter(self.choices)
            parts.append("选择 " + "；".join(
                f"{name}×{n}" if n > 1 else name for name, n in counts.items()
            ))
        if self.victory:
            parts.append("战斗胜利")
        if self.defeat:
            parts.append("战斗失败（继续）")
        if self.start_gold is not None or self.end_gold is not None:
            g0 = "?" if self.start_gold is None else str(self.start_gold)
            g1 = "?" if self.end_gold is None else str(self.end_gold)
            parts.append(f"金币 {g0}→{g1}")
        if self.start_level is not None or self.end_level is not None:
            l0 = "?" if self.start_level is None else str(self.start_level)
            l1 = "?" if self.end_level is None else str(self.end_level)
            parts.append(f"Lv{l0}→Lv{l1}")
        if not parts:
            parts.append("经过/等待转场")
        return f"【{self.node}】" + "；".join(parts)


class RunNarrator:
    """Maintain human-readable per-node stories for one agent run."""

    def __init__(self) -> None:
        self.current: NodeStory | None = None
        self.stories: list[NodeStory] = []
        self.flushed = 0
        self._gear_seen = 0
        self._last_screen: str | None = None
        self._refresh_lock_announced: set[str] = set()
        self._refresh_stall_announced: set[str] = set()

    @staticmethod
    def _node_label(snap: Any, led: Any) -> str | None:
        node = getattr(led, "node", None) or getattr(snap, "node", None)
        return str(node) if node else None

    def _start(self, node: str, led: Any) -> NodeStory:
        story = NodeStory(node=node)
        story.note_state(led)
        self.current = story
        self.stories.append(story)
        self._gear_seen = len(getattr(led, "equipped_items", []) or [])
        return story

    def observe(self, snap: Any, led: Any, *, prev_node: str | None = None) -> list[str]:
        """Call after ledger.observe(snapshot); returns node summaries just closed."""
        out: list[str] = []
        node = self._node_label(snap, led)
        # 准备阶段（首页/选难度/权能）也不产生噪音；一旦进入 1-1 才开始记节点。
        if self.current is None:
            if node is None:
                return out
            self._start(node, led)
        elif node is not None and node != self.current.node:
            self.current.note_state(led)
            self.current.end_gold = int(led.gold) if getattr(led, "gold", None) is not None else self.current.end_gold
            out.append(self.current.line())
            self.flushed += 1
            self._start(node, led)
        story = self.current
        assert story is not None
        story.note_state(led)
        if snap.screen == "shop" and bool(getattr(snap, "refresh_banned", False)):
            if story.node not in self._refresh_lock_announced:
                self._refresh_lock_announced.add(story.node)
                story.meaningful = True
                out.append(f"[{story.node}] 商店当前显示「禁止刷新」：暂停刷新操作，改买牌/升星/上阵或继续探索")
        if story.node in list(getattr(led, "refresh_blocked_nodes", []) or []):
            if story.node not in self._refresh_stall_announced:
                self._refresh_stall_announced.add(story.node)
                story.meaningful = True
                out.append(f"[{story.node}] 连续刷新后金币/报价没有变化：已停止无效刷新，继续正常决策")
        # 现成装备/铸造在实际生效后由账本追加；用长度差同步展示。
        items = list(getattr(led, "equipped_items", []) or [])
        if len(items) > self._gear_seen:
            for item in items[self._gear_seen:]:
                if isinstance(item, dict):
                    name = str(item.get("name") or item.get("choice") or "装备").replace("装备素材", "")
                    if name and name not in story.equipped:
                        story.equipped.append(name)
                    story.meaningful = True
            self._gear_seen = len(items)
        if snap.screen == "victory" and not story.victory:
            story.victory = True
            story.meaningful = True
        if snap.screen == "defeat" and not story.defeat:
            story.defeat = True
            story.meaningful = True
        self._last_screen = snap.screen
        return out

    def on_action(self, snap: Any, action: Any, led: Any) -> list[str]:
        """Call after executing/applying an action. Returns concise live lines."""
        if self.current is None:
            return []
        story = self.current
        story.note_state(led)
        meta = getattr(action, "meta", None) or {}
        label = str(getattr(action, "label", "") or "")
        node = story.node
        lines: list[str] = []
        kind = str(getattr(action, "kind", ""))
        if kind in {"wait", "fallback"}:
            return lines
        if meta.get("purchase"):
            name = str(meta.get("name") or label.removeprefix("购买"))
            cost = int(meta.get("cost") or 0)
            story.purchases[name] += 1
            story.meaningful = True
            lines.append(f"[{node}] 买入 {name}" + (f"（-{cost}金）" if cost else ""))
        elif meta.get("blessing_refresh") is not None:
            story.blessing_refreshes += 1
            story.meaningful = True
            q = {"gold": "金色", "blue": "蓝色", "bronze": "铜色"}.get(str(meta.get("blessing_quality")), "普通")
            lines.append(f"[{node}] 祝福品质较弱：刷新『{meta.get('blessing_name') or '祝福'}』（{q}）")
        elif meta.get("blessing_choice"):
            name = str(meta.get("blessing_choice"))
            q = {"gold": "金色", "blue": "蓝色", "bronze": "铜色"}.get(str(meta.get("blessing_quality")), "普通")
            item = f"{name}（{q}）"
            story.blessings.append(item)
            story.meaningful = True
            lines.append(f"[{node}] 选中祝福：{item}")
            effect_seen = str(meta.get("blessing_effect_text") or "")
            if meta.get("blessing_harmful") or ability_lock_from_text(effect_seen):
                note = risk_note(name, effect_seen) or "该祝福可能限制后续操作，已记为风险项。"
                lines.append(f"[{node}] 风险提示：{note}")
        elif meta.get("xp_purchase"):
            story.xp_bought += 1
            story.meaningful = True
            lines.append(f"[{node}] 买1次经验（-4金，提升等级/人口）")
        elif meta.get("refresh"):
            rk = str(meta.get("refresh"))
            story.refresh[rk] += 1
            story.meaningful = True
            names = {"limited": "限定刷新", "free": "免费刷新", "paid": "付费刷新"}
            lines.append(f"[{node}] {names.get(rk, '刷新')}")
        elif meta.get("deploy_target"):
            story.deployed += 1
            story.meaningful = True
            info = dict(meta.get("deploy_info") or {})
            who = str(info.get("name") or "")
            target = meta.get("deploy_target") or []
            slot = "主战" if len(target) == 2 and int(target[1]) < 350 else "后援"
            lines.append(f"[{node}] {'换人' if meta.get('deploy_replace') else '上阵'} {who or '成员'}→{slot}".replace("  →", "→"))
        elif label in {"出售冗余成员", "出售冗余", "出售低价值成员"} or meta.get("sell"):
            story.sold += 1
            story.meaningful = True
            if meta.get("liquidate_bench"):
                lines.append(
                    f"[{node}] 出售闲置成员 {meta.get('cull_name') or '冗余牌'}"
                    + (f"（+{meta['cull_price']}金）" if meta.get("cull_price") else "")
                    + "，换钱继续刷新找可提升战力的牌"
                )
            else:
                lines.append(f"[{node}] 出售一张冗余成员")
        elif snap.screen == "qiji_choice" and kind == "click":
            word = label.replace("契机挑战：选", "") or label
            story.choices.append(f"机遇-{word}")
            story.meaningful = True
            lines.append(f"[{node}] 机遇抉择：{word}")
        elif snap.screen == "event_options" and kind in {"click", "drag"}:
            chosen = label or "已选"
            story.choices.append(f"事件-{chosen}")
            story.meaningful = True
            lines.append(f"[{node}] 事件选择：{chosen}")
        elif meta.get("equip_choice"):
            # 账本刚追加时 observe 下一次会同步；本行给即时反馈即可。
            name = str(getattr(snap, "title", None) or meta.get("equip_choice"))
            lines.append(f"[{node}] 铸造方向：{meta.get('equip_choice')}")
        elif meta.get("equip_ready"):
            lines.append(f"[{node}] 现成装备已拖给主战，等待生效确认")
        return lines

    def finish(self, led: Any) -> list[str]:
        """Return summaries not yet flushed (for the final recap)."""
        if self.current is not None:
            self.current.note_state(led)
        pending = [s.line() for s in self.stories[self.flushed:]]
        self.flushed = len(self.stories)
        return pending
