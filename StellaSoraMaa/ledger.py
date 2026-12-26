"""跨帧的轻量对局账本。只记 OCR/动作可证实的事，不伪造隐藏游戏状态。"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

from .perception import Snapshot


@dataclass
class RunLedger:
    node: str | None = None
    gold: int | None = None
    level: int | None = None
    xp: int | None = None
    xp_max: int | None = None
    purchases: dict[str, int] = field(default_factory=dict)
    refresh_by_node: dict[str, int] = field(default_factory=dict)
    victory_nodes: list[str] = field(default_factory=list)
    qiji_choices: list[dict[str, Any]] = field(default_factory=list)
    event_choices: list[dict[str, Any]] = field(default_factory=list)
    # v1.3：同一契机事件里被视觉灰锁/曾点击但画面不变化的选项，按事件
    # 选项文本指纹封存；旧经验若再指向它，执行前由本地守卫改选。
    event_blocked: dict[str, list[int]] = field(default_factory=dict)
    pending_event_attempt: dict[str, Any] | None = None
    event_wait_count: int = 0
    # v1.2：祝福页的刷新/最终选择仅记已点击事实。每节点每卡自带刷新只按一次，
    # 避免陈旧识别结果让我们对同一卡反复点圆钮而卡死。
    blessing_rerolls: dict[str, list[int]] = field(default_factory=dict)
    blessing_choices: list[dict[str, Any]] = field(default_factory=list)
    # v1.5：认出商店被「封闭建设」一类祝福锁住，或连续刷新后金币/报价都不变。
    # 两者都只在当前节点阻止继续点刷新；换节点自然重新判断。
    refresh_lock_nodes: list[str] = field(default_factory=list)
    refresh_blocked_nodes: list[str] = field(default_factory=list)
    pending_refresh_check: dict[str, Any] | None = None
    refresh_stall_count: int = 0
    visited_screens: list[str] = field(default_factory=list)
    start_node: str | None = None
    final_metrics: dict[str, Any] = field(default_factory=dict)
    report_seen: bool = False
    home_after_report: bool = False
    report_gold: int | None = None
    report_level: int | None = None
    report_node: str | None = None
    # 主页左下角的账号级调查等级；批量探索据此决定是否已到当前满级。
    investigation_level: int | None = None
    investigation_level_start: int | None = None
    overcap_seen: bool = False
    actions_taken: int = 0
    # 真机反馈：同名成员已经在场上时，拖第二张同名板凳会弹「无法出战相同的
    # 成员」且位置不变。记下最近一次上阵的来源槽，在下一次观察出现该提示
    # 时把它标为本轮商店的重复候选，之后换下一张板凳牌上阵。
    pending_deploy_src: int | None = None
    # v0.7.1 真机：拖拽后首帧会被拖拽/出售高亮覆盖，toast 文字来不及被 OCR
    # 读到。动作前后都看棋盘槽位：人口没有增加就说明这次上阵没生效（通常是
    # 同名拒绝），直接封存源槽；人口增加则清掉 pending，绝不靠碰运气读 toast。
    pending_deploy_before: int | None = None
    blocked_deploy_src: list[int] = field(default_factory=list)
    # v0.8 站位感知：通过只读“单位详情”识别板凳牌，再把身份随上阵/替换移动。
    # key = "x,y"（1280x720 后台坐标）；值含 name/raw_name/archetype。
    unit_info: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_probe: dict[str, Any] | None = None
    probe_wait_count: int = 0
    probe_failed_slots: list[int] = field(default_factory=list)
    pending_deploy_target: list[int] | None = None
    pending_deploy_info: dict[str, Any] | None = None
    pending_deploy_replacing: bool = False
    pending_deploy_bench_before: list[int] = field(default_factory=list)
    # 自动装备：只记录由真实画面/操作证实的流程状态。
    # 点开右侧图标 → pending_inspect_item；查明是装备素材 → pending_material；
    # 拖到主力并选择铸造方向 → equipped_items。
    inventory_ignored: list[str] = field(default_factory=list)
    pending_inspect_item: dict[str, Any] | None = None
    pending_material: dict[str, Any] | None = None
    pending_equip: dict[str, Any] | None = None
    # v1.1：右侧现成装备（紫/金）详情确认后，拖给主力的待核验载荷。
    # 与 pending_equip（素材，会先出现铸造四选一）不同，现成装备应当
    # 拖上去立刻生效；用库存图标是否消失来核验成功。
    pending_ready_equip: dict[str, Any] | None = None
    pending_ready_check: dict[str, Any] | None = None
    ready_wait_count: int = 0
    equipped_items: list[dict[str, Any]] = field(default_factory=list)
    inspect_wait_count: int = 0
    # 入场白光有时在牌已发下后仍持续约半秒；记录已经为同一批库存等待
    # 了几次动画，跨过瞬时“占用已出现”的帧，最多等两次再点素材。
    equip_intro_waits: int = 0
    # 点击库存可能恰好落在转场/闪烁上。详情等待超时后允许重点同一个仍
    # 在右栏的图标一次，避免将真素材误记入永久忽略列表。
    inspect_retry_count: int = 0
    equip_wait_count: int = 0
    # v1.1 真机（3-7）：素材详情和拖拽都读到，但首拖偶发没被游戏接收。
    # 未出现铸造界面时，带回原素材有界重试一次，而不是立刻永久忽略。
    equip_retry_count: int = 0
    # v1.1：主页“待扩充”角标是当前开放上限的真正证据；None 表示本帧未读到。
    investigation_expandable: bool | None = None
    # v1.1：目标深度高于已解锁上限时记录上一帧位置；同一位置再出现说明
    # 已经顶到解锁上限，立即顺延到当前可选的最高难度，不能无限拖。
    depth_probe_last: int | None = None
    depth_probe_stuck: int = 0
    depth_effective: int | None = None
    # v1.6：最高难度入口。若界面显示“返回最高深度”，最多点一次让它
    # 回到已解锁最高；所有向上拖拽/探测都已取消。
    depth_return_clicks: int = 0
    depth_return_waits: int = 0
    # v1.8：权能横排轮播。开局视口在左侧；去右侧只拖一次，并由实际
    # 点击+确认记录最终选择，供日志/复盘和确认按钮回退坐标使用。
    authority_scroll_pos: str = ""
    authority_selected: str | None = None
    authority_choice_x: int | None = None

    def observe(self, snap: Snapshot) -> None:
        if snap.screen == "home" and snap.investigation_level is not None:
            if self.investigation_level_start is None:
                self.investigation_level_start = int(snap.investigation_level)
            self.investigation_level = int(snap.investigation_level)
        if snap.screen == "home" and snap.investigation_expandable is not None:
            self.investigation_expandable = bool(snap.investigation_expandable)
        if snap.node and snap.node != self.node:
            self.node = snap.node
            if self.start_node is None:
                self.start_node = snap.node
        if snap.gold is not None:
            self.gold = snap.gold
        if snap.screen == "shop" and bool(getattr(snap, "refresh_banned", False)):
            locked_node = str(snap.node or self.node or "?")
            if locked_node not in self.refresh_lock_nodes:
                self.refresh_lock_nodes.append(locked_node)
        # v1.5 防假成功/防死循环：付费刷新成功应扣金；免费/限定也应换一批报价。
        # 一次可能是吞点击，允许再试一次；连续两次画面指标完全没变就封存本节点刷新。
        if self.pending_refresh_check and snap.screen == "shop":
            check = self.pending_refresh_check
            self.pending_refresh_check = None
            check_node = str(check.get("node") or "?")
            now_node = str(snap.node or self.node or "?")
            if check_node == now_node:
                sig_now = self._refresh_offer_signature(snap)
                sig_before = tuple(check.get("offers") or ())
                offers_changed = bool(sig_now) and bool(sig_before) and sig_now != sig_before
                paid_ok = (
                    check.get("kind") == "paid"
                    and snap.gold is not None and check.get("gold") is not None
                    and int(snap.gold) < int(check["gold"])
                )
                if offers_changed or paid_ok:
                    self.refresh_stall_count = 0
                    if check_node in self.refresh_blocked_nodes:
                        self.refresh_blocked_nodes.remove(check_node)
                elif sig_now or check.get("kind") == "paid":
                    self.refresh_stall_count += 1
                    if self.refresh_stall_count >= 2 and check_node not in self.refresh_blocked_nodes:
                        self.refresh_blocked_nodes.append(check_node)
            else:
                self.refresh_stall_count = 0
        if snap.level is not None:
            self.level = snap.level
        if snap.xp is not None:
            self.xp = snap.xp
        if snap.xp_max is not None:
            self.xp_max = snap.xp_max
        if snap.screen not in ("unknown",):
            if not self.visited_screens or self.visited_screens[-1] != snap.screen:
                self.visited_screens.append(snap.screen)
                if len(self.visited_screens) > 200:
                    self.visited_screens = self.visited_screens[-200:]
        if snap.screen == "victory" and snap.node and snap.node not in self.victory_nodes:
            self.victory_nodes.append(snap.node)
        if snap.screen == "report":
            self.report_seen = True
            self.report_gold = self.gold
            self.report_level = self.level
            self.report_node = self.node
        if self.report_seen and snap.screen == "home":
            self.home_after_report = True
        if "无法出战相同的成员" in snap.text and self.pending_deploy_src is not None:
            src = int(self.pending_deploy_src)
            if src not in self.blocked_deploy_src:
                self.blocked_deploy_src.append(src)
            self.pending_deploy_src = None
            self.pending_deploy_before = None

    def observe_occupancy(self, occ: dict[str, Any] | None) -> None:
        """用棋盘占用核对上一次拖拽上阵是否真的增加人口。

        真机 v0.7：同名单位被拒时，立即截图只有拖拽高亮和半透明底字，画面
        分类为 unknown；等恢复成 shop 后 toast 已消失。只监听文字会无限重试
        同一个源槽。这里仅在已识别的 board/shop 占用上结算，拖拽动画帧不结算。
        """
        if not isinstance(occ, dict):
            return
        # v1.0.1 真机修复：这里曾每帧按“本帧识别到的占用”清理身份。
        # 但开箱白光、转场、单位详情弹层都会让 occupancy 暂时少报若干槽位，
        # 于是主战身份被误删；后续新核（如璟麟）只能当未知牌，被错误放进
        # 后援空位而不是换下弱主战。保持身份是“观察到的身份”，不是“只
        # 存在于本帧的像素”；主战/后援槽的离开由拖拽结算明确更新。
        valid = {
            *(f"{int(x)},632" for x in (occ.get("bench") or [])),
            *(f"{int(p[0])},{int(p[1])}" for p in (occ.get("main") or [])),
            *(f"{int(p[0])},{int(p[1])}" for p in (occ.get("support") or [])),
        }
        if self.unit_info:
            for key in list(self.unit_info):
                if key in valid:
                    continue
                # 主战三格与后援六格身份保留，直到一次成功的拖拽结算覆盖/
                # 移走它。开箱白光、入场和人员详情里 occupancy 会暂时只识别
                # 到部分上阵牌，不能把这种瞬时漏检当作离场。
                if not key.endswith(",632"):
                    continue
                # v1.0.2 真机：板凳槽会合并后立刻复用。三张同名合成后，旧
                # “璟麟”槽 382 仍被缓存，很快新买的师渺也落在这里；若允许
                # 几次缺席的宽限，就会把师渺误认成旧璟麟而不去读详情。
                # 因此板凳身份只对当前帧负责：不在当前 bench 列表就立刻
                # 失效，下次出现由只读探针重新确认。
                self.unit_info.pop(key, None)
        if self.pending_deploy_src is None:
            return
        before = self.pending_deploy_before
        if before is None:
            return
        total = len(occ.get("main") or []) + len(occ.get("support") or [])
        src = int(self.pending_deploy_src)
        target = tuple(self.pending_deploy_target) if self.pending_deploy_target else None
        replacing = bool(self.pending_deploy_replacing)
        info = dict(self.pending_deploy_info or self.unit_info.get(f"{src},632") or {})
        benches = {int(x) for x in (occ.get("bench") or [])}
        bench_before = {int(v) for v in self.pending_deploy_bench_before}
        main_now = {tuple(p) for p in (occ.get("main") or [])}
        support_now = {tuple(p) for p in (occ.get("support") or [])}
        # v0.9.1: 后援槽位也必须结算。此前只查 main_now，导致放到下排的
        # 鸢尾等身份永远未写入 unit_info，后续站位把真后援当未知、用旧
        # 过渡牌（如卫队侍从）将其换掉；这是实跑 2-1 发现的问题。
        moved_in = target is not None and (target in main_now or target in support_now) and (total > int(before) or replacing)
        self.pending_deploy_src = None
        self.pending_deploy_before = None
        self.pending_deploy_target = None
        self.pending_deploy_info = None
        self.pending_deploy_replacing = False
        self.pending_deploy_bench_before = []
        if moved_in and target is not None:
            key = f"{target[0]},{target[1]}"
            old = self.unit_info.get(key)
            if info:
                self.unit_info[key] = info
            self.unit_info.pop(f"{src},632", None)
            # 换人时旧主战会回板凳；通常原位交换，若出现新的板凳坐标也可接管。
            if replacing and old:
                added = [x for x in benches if x not in bench_before]
                if added:
                    self.unit_info[f"{max(added)},632"] = old
                elif src in benches:
                    self.unit_info[f"{src},632"] = old
        elif total <= int(before):
            if src not in self.blocked_deploy_src:
                self.blocked_deploy_src.append(src)

    @staticmethod
    def _refresh_offer_signature(snap: Snapshot) -> tuple[Any, ...]:
        """只用于判断“刷新后商店看起来是否变了”的轻量指纹。"""
        return tuple(
            (
                str(o.get("known_name") or o.get("raw_name") or ""),
                o.get("cost"),
            )
            for o in (snap.offers or [])
        )

    def apply_action(self, action: Any, snap: Snapshot, occ: dict[str, Any] | None = None) -> None:
        """动作发出后先做保守预测；下一帧 OCR 会覆盖真实值。"""
        self.actions_taken += 1
        kind = getattr(action, "kind", "")
        meta = getattr(action, "meta", {}) or {}
        label = getattr(action, "label", "")
        if label == "上阵" and getattr(action, "x", None) is not None:
            self.pending_deploy_src = int(action.x)
            self.pending_deploy_before = (
                len(occ.get("main") or []) + len(occ.get("support") or [])
                if isinstance(occ, dict) else None
            )
            self.pending_deploy_target = list(meta.get("deploy_target") or []) or None
            self.pending_deploy_info = dict(meta.get("deploy_info") or {})
            self.pending_deploy_replacing = bool(meta.get("deploy_replace"))
            self.pending_deploy_bench_before = list((occ or {}).get("bench") or [])
        elif label == "继续探索" or label == "出售冗余成员":
            self.pending_deploy_src = None
            self.pending_deploy_before = None
            self.blocked_deploy_src = []
            self.pending_deploy_target = None
            self.pending_deploy_info = None
            self.pending_deploy_replacing = False
            self.pending_deploy_bench_before = []
        if kind == "click" and meta.get("purchase"):
            name = meta.get("name")
            cost = int(meta.get("cost") or 0)
            if name:
                self.purchases[name] = self.purchases.get(name, 0) + 1
            if self.gold is not None:
                self.gold = max(0, self.gold - cost)
        elif kind == "click" and meta.get("xp_purchase"):
            if self.gold is not None:
                self.gold = max(0, self.gold - 4)
            # 升级所需的具体 XP 交给下一帧 OCR；这里不做积分猜测。
        elif kind == "click" and meta.get("refresh"):
            node = snap.node or self.node or "?"
            self.refresh_by_node[node] = self.refresh_by_node.get(node, 0) + 1
            self.pending_refresh_check = {
                "node": node,
                "kind": meta.get("refresh"),
                "gold": snap.gold,
                "offers": self._refresh_offer_signature(snap),
            }
        elif kind == "click" and meta.get("blessing_refresh") is not None:
            node = snap.node or self.node or "?"
            slots = self.blessing_rerolls.setdefault(node, [])
            slot = int(meta["blessing_refresh"])
            if slot not in slots:
                slots.append(slot)
        elif kind == "click" and meta.get("blessing_choice"):
            chosen_name = str(meta.get("blessing_choice") or "")
            try:
                from .blessings import lookup_blessing

                info = lookup_blessing(chosen_name)
            except Exception:
                info = None
            self.blessing_choices.append({
                "node": snap.node or self.node,
                "name": chosen_name,
                "quality": meta.get("blessing_quality"),
                "slot": meta.get("blessing_slot"),
                "effect_seen": meta.get("blessing_effect_text"),
                "effect_book": info.effect if info else None,
                "risk_book": info.risk if info else None,
                "risk_flag": bool(meta.get("blessing_harmful")),
            })
        if kind == "click" and snap.screen == "event_options" and meta.get("event_signature") is not None:
            self.pending_event_attempt = {
                "signature": str(meta.get("event_signature")),
                "row": int(meta.get("event_row", -1)),
                "label": str(meta.get("event_label") or label),
            }
            self.event_wait_count = 0
        if kind == "drag" and meta.get("equip_material"):
            # 拖拽已发出，等下一帧出现铸造方向界面。
            self.pending_equip = dict(meta.get("equip_payload") or {"sig": meta.get("equip_material")})
            self.equip_wait_count = 0
        if kind == "drag" and meta.get("equip_ready"):
            # 现成紫/金装备：拖拽后不出铸造界面，下一帧直接核验库存
            # 是否减少，确认后才计作已装备，绝不把“拖失败”算进三人
            # 每人三件的上限。
            self.pending_ready_check = dict(meta.get("equip_payload") or {"sig": meta.get("equip_ready")})
            self.ready_wait_count = 0
        if kind == "click" and meta.get("equip_choice"):
            item = dict(self.pending_equip or {})
            item["choice"] = meta.get("equip_choice")
            # 材料可能来自「素材抽屉」：此时没有经过详情弹层，pending_equip
            # 可以只有指纹。账本仍要留下可读的装备名，避免汇总出现“装备 装备”
            # 或只有 choice 的裸条目。
            item.setdefault("name", "铸造装备")
            if meta.get("equip_target"):
                item["target"] = meta.get("equip_target")
            self.equipped_items.append(item)
            self.pending_equip = None
            self.equip_wait_count = 0
            self.equip_retry_count = 0
        if kind == "click" and meta.get("depth_return"):
            self.depth_return_clicks += 1
            self.depth_return_waits = 0
        if kind == "drag" and meta.get("authority_scroll"):
            self.authority_scroll_pos = str(meta["authority_scroll"])
        if kind == "click" and meta.get("authority_choice"):
            self.authority_selected = str(meta["authority_choice"])
            self.authority_choice_x = int(meta.get("authority_x") or (getattr(action, "x", None) or 0))
        if kind == "click" and meta.get("authority_confirm"):
            self.authority_selected = str(meta["authority_confirm"])
        if kind == "click" and meta.get("probe_src") is not None:
            self.pending_probe = {"src": int(meta["probe_src"])}
            self.probe_wait_count = 0
        if label == "继续探索":
            self.overcap_seen = False

    def spent(self, name: str) -> int:
        return int(self.purchases.get(name, 0))

    def refreshes(self, node: str | None) -> int:
        return int(self.refresh_by_node.get(node or self.node or "?", 0))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "RunLedger":
        if not path.is_file():
            return cls()
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            allowed = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
            return cls(**allowed)
        except Exception:
            return cls()


# 打过的节点历史里，下一节点地址仅用于日志提示；不把状态机的正确性建立在它上面。
ROUTE_HINTS = (
    "1-1", "1-2", "1-3", "1-4", "1-5", "1-6", "1-7",
    "2-1", "2-2", "2-3", "2-4", "2-5", "2-6", "2-7",
    "3-1", "3-2", "3-3", "3-4", "3-5", "3-6", "3-7",
)


def readable_ledger(led: RunLedger) -> dict[str, Any]:
    d = led.to_dict()
    # 不把完整购买账本逐项重复；保留原字典供 UI 显示。
    return d
