"""尖兵陷阵 v0.2 感知层：后台截图 -> OCR -> 屏幕状态。

不调用 CUA、不抓包、不改内存，只读截图。使用项目自带 runtime：
  <python> tools/jbxz_vision.py IMAGE_OR_NAME [...]
  <python> tools/jbxz_vision.py --json run3_228_report

RapidOCR/Maa 均从项目 ``runtime/`` 加载，不依赖外部目录。
识别失败或画面在转场时返回 unknown，绝不让调用者猜一个高置信度状态。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BG = ROOT / "data" / "debug"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from runtime_bootstrap import activate  # noqa: E402
activate()


@dataclass
class Token:
    text: str
    score: float
    x: int
    y: int
    w: int
    h: int


@dataclass
class Observation:
    source: str
    screen: str
    tokens: list[Token]
    signals: list[str]

    def text(self) -> str:
        return " | ".join(t.text for t in self.tokens)


_OCR = None


def get_ocr():
    """Lazy-load the recognizer once per process.

    The CPU defaults used by rapidocr_onnxruntime try to occupy every core,
    which on this laptop made a 1280x720 frame take ~1.5-2 s.  Keeping the
    same model/input resolution/classifier but pinning a small, stable pool
    measured ~3-4x faster.  Both values can still be overridden by env.
    """
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR

        def _env_threads(name: str, default: int) -> int:
            try:
                return int(os.getenv(name, str(default)))
            except (TypeError, ValueError):
                return default

        intra = _env_threads("STELLASORAMAA_OCR_INTRA_THREADS", 4)
        inter = _env_threads("STELLASORAMAA_OCR_INTER_THREADS", 1)
        try:
            _OCR = RapidOCR(intra_op_num_threads=intra, inter_op_num_threads=inter)
        except Exception:
            # Older RapidOCR builds may not accept these kwargs; correctness first.
            _OCR = RapidOCR()
    return _OCR


def resolve_path(arg: str) -> Path:
    p = Path(arg)
    if p.exists():
        return p
    for suffix in (".png", ".npy"):
        q = BG / f"{arg}{suffix}"
        if q.exists():
            return q
    raise FileNotFoundError(arg)


def recognize(source: str | Path | Any) -> list[Token]:
    """Run OCR on a PNG/JPEG path, a .npy BGR frame, or an in-memory BGR ndarray."""
    if isinstance(source, (str, Path)):
        inp: Any = str(resolve_path(str(source)))
    else:
        inp = source
    res, _ = get_ocr()(inp)
    out: list[Token] = []
    for box, text, score in res or []:
        xs = [int(p[0]) for p in box]
        ys = [int(p[1]) for p in box]
        x, y = min(xs), min(ys)
        out.append(Token(str(text).strip(), float(score), x, y, max(xs) - x, max(ys) - y))
    return out


def _compact(tokens: list[Token]) -> str:
    return re.sub(r"\s+", "", "".join(t.text for t in tokens))


def classify(tokens: list[Token]) -> tuple[str, list[str]]:
    """Classify a settled 1280x720 frame from OCR only (no hidden game state)."""
    s = _compact(tokens)
    hits: list[str] = []

    def any_in(*words: str) -> bool:
        found = [w for w in words if w in s]
        hits.extend(found)
        return bool(found)

    # Final/report first: both can contain combat words and '继续'.
    if any_in("终盘胜利") or ("行动表现" in s and "超限战绩" in s):
        return "final_score", hits
    if any_in("伤害统计", "查看战报"):
        return "report", hits
    # 上次异常中断/暂时离开后仍保存着深度调查进度。回主页点「调查开始」时
    # 会先弹隐私/继承确认，文字固定；选「继续调查」保留已有进度，不选红色「放弃」。
    if (any_in("进行中的深度调查")
            or ("是否继续调查" in s and "继续调查" in s and "放弃" in s and "提示" in s)):
        hits.append("进行中的调查确认")
        return "resume_confirm", hits
    # 出战人数未满时点「继续探索」会弹出模态确认框，背景棋盘/商店被模糊，
    # OCR 仍可能读到背景零碎文字；若继续等 unknown，离线版会一直等到超时。
    # 这是固定文字的高置信度弹窗，必须先于背景和通用提示分类。
    if (any_in("出战人数未满")
            or ("人数未满" in s and "是否确认探索" in s)
            or ("人数未满" in s and "确认探索" in s and "取消" in s and "提示" in s)):
        hits.append("人数未满确认")
        return "underfilled_confirm", hits
    if any_in("战斗胜利"):
        return "victory", hits
    if any_in("超限之战") and ("点击空白处继续" in s or len(s) < 40):
        return "overlimit_title", hits
    if any_in("总伤害", "已生存", "存活至00:30"):
        return "overlimit_battle", hits
    if any_in("关怀备至", "妈妈吗"):
        return "overlimit_comic", hits
    if any_in("帷幕后的人偶", "惟幕后的人偶", "故事仍在继续") and "点击继续" in s:
        return "ending_story", hits
    # Authority screens quote passive descriptions that also contain '阶段1/2/3',
    # so they must be checked before stage pages.
    # v1.8：权能卡是横排轮播，可能出现七种中的任意四张。不能只认旧的
    # 第四张“心怀宏伟”；确认后该卡会放大、标题上移且出现确认按钮。
    _authority_names = ("均衡之国的魔王", "本性天真的魔王", "指引胜利的魔王", "心怀宏伟的魔王",
                        "冠冕附身的魔王", "积攒智慧的魔王", "尝试理解的魔王")
    _authority_hits = [name for name in _authority_names if any_in(name)]
    if any_in("魔王权能") and (_authority_hits or any_in("和谐天平", "混沌巧舌", "稳健复盘", "直觉投资", "魔王炫音", "天降正义", "绝境鼓舞")):
        return "authority_confirm" if "确认" in s else "authority_select", hits
    if any_in("阶段") and any_in("点击空白处继续") and not any_in("阶段选择"):
        return "stage_intro", hits
    if any_in("阶段") and len(tokens) <= 12 and any_in("1", "2", "3"):
        return "stage_clear", hits
    if any_in("契机挑战", "稳妥推进", "深入险境", "背水一战"):
        return "qiji_choice", hits
    if any_in("契机事件", "返回备战") and not any_in("自动战斗"):
        # Story page first; option page has several selectable sentences.
        option_words = ("带上同伴离开", "不提交任何申请", "支援已经足够", "安慰门后的人", "临危决断")
        if any(w in s for w in option_words):
            return "event_options", hits
        if "点击继续" in s:
            return "event_story", hits
        return "event_options", hits
    if any_in("调查开始", "调查等级") and any_in("尖兵陷阵"):
        return "home", hits
    if any_in("深度选择") and any_in("开始行动"):
        return "depth_select", hits
    # 12.22 装备：点右侧素材图标弹出的详情提示；拖素材到棋子后弹出的
    # 四方向铸造选择。两者在此之前都会落到 unknown。
    if any_in("铸造方向") or any_in("请选择稀有装备"):
        return "equip_forge", hits
    if any_in("装备素材") and any_in("成员装配后", "装备预览"):
        return "equip_info", hits
    if any_in("战斗胜利") or any_in("继续探索") and any_in("战斗胜利"):
        return "victory", hits
    if any_in("自动战斗"):
        return "battle", hits
    # Shop is a superset of the board: both have 贤才商店/继续探索.
    if any_in("限定刷新", "免费刷新") and any_in("贤才商店"):
        return "shop", hits
    if any_in("继续探索") and any_in("贤才商店") and any_in("购买经验"):
        return "board", hits
    # Some narrative events don't OCR the top-left header; title + click-to-continue is enough.
    if any_in("点击继续", "点击空白处继续"):
        return "story", hits
    if any_in("战斗胜利"):
        return "victory", hits
    # 大厅的背景立绘/看板娘会随账号或时段变化，OCR 对新账号有时读不出
    # 右下角艺术字「出发」。因此不要依赖某一个艺术字或玩家昵称，而用
    # 顶部两排固定功能入口的组合来判断主界面；只有至少两左两右同时
    # 命中才认，避免把普通弹窗/活动页误判成大厅。
    exact_labels = {t.text.replace(" ", "") for t in tokens}
    lobby_left = [w for w in ("活动", "商城", "基金", "待办") if w in exact_labels]
    lobby_right = [w for w in ("任务", "心链", "采购", "委托") if w in exact_labels]
    if len(lobby_left) >= 2 and len(lobby_right) >= 2:
        hits.extend(lobby_left + lobby_right)
        return "main_lobby", hits
    # 玩法选择页右上固定网格。尖兵陷阵按钮本身也可能被 OCR 漏掉，
    # 这时用至少三个玩法名作为布局锚点；启动预检会点击网格里的尖兵坐标。
    sortie_modes = ("星塔探索", "悬赏试炼", "心危擂台", "真格挑战", "灾变防线", "联合讨伐", "猎影合围")
    mode_hits = [w for w in sortie_modes if any(w in t for t in exact_labels)]
    gap_visible = any("尖兵陷阵" in t for t in exact_labels)
    if gap_visible and mode_hits:
        hits.extend(mode_hits + ["尖兵陷阵"])
        return "sortie_menu", hits
    if len(mode_hits) >= 3:
        hits.extend(mode_hits)
        return "sortie_menu", hits
    return "unknown", hits


def observe(source: str | Path | Any, *, show: str | None = None) -> Observation:
    tokens = recognize(source)
    screen, signals = classify(tokens)
    label = show or (Path(str(source)).name if isinstance(source, (str, Path)) else "<memory>")
    return Observation(label, screen, tokens, signals)


def parse_report(tokens: list[Token]) -> dict[str, Any]:
    """Read the values visible on 终盘战报; return only fields confidently found."""
    out: dict[str, Any] = {}
    s = _compact(tokens)
    flat = " ".join(t.text for t in tokens)
    m = re.search(r"深度\s*(\d+)", flat)
    if m:
        out["depth"] = int(m.group(1))
    m = re.search(r"结局[:：]\s*([^\s|]+)", flat)
    if m:
        out["ending"] = m.group(1).replace("惟幕", "帷幕")
    # Numbers after labels are layout-driven, not regex-only.
    def value_after(label: str, pattern: str = r"\d+") -> str | None:
        for a, b in zip(tokens, tokens[1:]):
            if label in a.text.replace(" ", ""):
                if a.y - 20 <= b.y <= a.y + 45 and re.fullmatch(pattern, b.text.strip()):
                    return b.text.strip()
        return None

    val = value_after("魔王理智")
    if val:
        out["sanity"] = int(val)
    val = value_after("贤才经济")
    if val:
        out["economy"] = int(val)
    # The large score is the bold number near the top between depth and sanity.
    # Do not just take max(): 贤才经济 can legitimately be larger than 终盘分数
    # (real run4g: score 207, economy 213).  Anchor on the 魔王理智 label and
    # select the right-most numeric token to its left on the headline row.
    sanity_label = next(
        (t for t in tokens if "魔王理智" in t.text.replace(" ", "")), None
    )
    headline = [
        (t.x, int(t.text))
        for t in tokens
        if re.fullmatch(r"\d{3,4}", t.text.strip()) and 70 <= t.y <= 125
    ]
    if sanity_label is not None:
        before_sanity = [(x, n) for x, n in headline if x + 5 < sanity_label.x]
        if before_sanity:
            out["score"] = max(before_sanity)[1]
    if "score" not in out and headline:
        out["score"] = max(n for _, n in headline)
    # Damage bars are numeric tokens above the portrait row, descending by y then x.
    dmg = []
    for t in tokens:
        if 430 <= t.y <= 510 and re.fullmatch(r"\d{4,7}", t.text):
            dmg.append(int(t.text))
    if len(dmg) >= 5:
        out["damage"] = dmg
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("images", nargs="+")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    for arg in args.images:
        obs = observe(arg, show=arg)
        if args.json:
            print(json.dumps(asdict(obs), ensure_ascii=False))
        else:
            print(f"{obs.source}: {obs.screen} [{','.join(obs.signals)}]")
            print("  " + obs.text())
        if obs.screen == "report" and not args.json:
            print("  parsed:", parse_report(obs.tokens))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
