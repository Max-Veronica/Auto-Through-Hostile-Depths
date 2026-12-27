"""命令行入口：一键实跑 / 只读预览 / 离线回放 / 自检。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agent import AutomationAgent, replay_decisions
from .authorities import ASK_AUTHORITY, AUTHORITIES, DEFAULT_AUTHORITY, authority_menu, resolve_authority
from .batch import BatchPlan, ask_batch_plan, probe_investigation_state, run_batch
from .config import LEARNED_FILE, ROOT, RunConfig, RunPaths, apply_runtime_environment
from .driver import MaaBackgroundDriver
from .learning import LearningStore
from .options import DEFAULT_OPTIONS_FILE, OptionsError
from .startup import StartupProbe, ensure_event_home
from .team_preset import ensure_team_preset


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="StellaSoraMaa", description="星塔旅人「尖兵陷阵」一键后台自动程序（MaaFramework + OCR + 完全离线本地策略）")
    p.add_argument("--dry-run", action="store_true", help="只截一帧、输出下一步建议，不执行点击")
    p.add_argument("--replay", nargs="+", metavar="PNG", help="离线回放给定截图，逐张输出本地策略动作，不操作游戏")
    p.add_argument("--doctor", action="store_true", help="只检查本地运行环境和依赖（不联网、不发输入）")
    p.add_argument("--options", metavar="TOML", default=None, help="指定总控配置文件（默认读取程序根目录 stella_sora_options.toml；也支持 STELLASORAMAA_OPTIONS）")
    p.add_argument("--show-options", action="store_true", help="打印总控文件合并命令行后实际生效的全部选项，不启动游戏")
    p.add_argument(
        "--depth", type=int, default=None,
        help="目标难度1-30；不填则交互询问（回车=当前已解锁最高难度；自动化调用建议明确指定）",
    )
    p.add_argument(
        "--authority", default=None, metavar="1-7|名称|ask",
        help="开局魔王权能：1–7、官方名称或 ask（列7项询问）；不填沿用总控，可自由选择七种魔王",
    )
    p.add_argument("--risk", choices=["safe", "balanced", "bold"], default=None, help="契机风险：safe更稳妥 / balanced默认平衡 / bold更进取")
    p.add_argument("--max-steps", type=int, default=None, help="仅调试用：可选的单局最大决策步数；默认不设步数上限")
    p.add_argument("--max-minutes", type=float, default=None, help="仅调试用：可选的单局分钟上限；默认不设时间上限")
    p.add_argument("--screenshot-every-action", dest="screenshot_every_action", action="store_true", default=None, help="覆盖总控：每个动作都保存截图")
    p.add_argument("--no-screenshot-every-action", dest="screenshot_every_action", action="store_false", default=None, help="覆盖总控：只保存关键证据截图")
    p.add_argument("--allow-paid-refresh", dest="allow_paid_refresh", action="store_true", default=None, help="覆盖总控：允许盈余花金币刷新")
    p.add_argument("--no-paid-refresh", dest="allow_paid_refresh", action="store_false", default=None, help="覆盖总控：禁止付费刷新")
    p.add_argument("--auto-equip", dest="auto_equip", action="store_true", default=None, help="覆盖总控：开启自动装备")
    p.add_argument("--no-auto-equip", dest="auto_equip", action="store_false", default=None, help="覆盖总控：关闭自动识别右栏装备素材并给主力铸造")
    p.add_argument("--fast", dest="fast", action="store_true", default=None, help="覆盖总控：快速节奏")
    p.add_argument("--safe-wait", dest="fast", action="store_false", default=None, help="覆盖总控：恢复旧版较长固定等待")
    p.add_argument("--self-evolve", dest="self_evolve", action="store_true", help="开启运行中经验自迭代（默认开启：通过节点即晋升新场景规则，并记录每局轨迹）")
    p.add_argument("--no-self-evolve", dest="self_evolve", action="store_false", help="关闭经验自迭代：不读取既有经验、不晋升规则、不写运行轨迹")
    p.set_defaults(self_evolve=None)
    p.add_argument("--team-preset-auto", dest="team_preset_auto", action="store_true", default=None, help="覆盖总控：开局前检查收藏并应用目标阵容预设，不存在则尝试导入分享码")
    p.add_argument("--no-team-preset-auto", dest="team_preset_auto", action="store_false", default=None, help="覆盖总控：跳过组队预设检查")
    p.add_argument("--team-preset-code", default=None, help="覆盖总控：要检查/导入的组队策略分享码（默认 oEvaR2Jj6r）")
    p.add_argument("--team-preset-title", default=None, help="覆盖总控：收藏中对应预设的标题（默认 3花令旅团3骑士精神）")
    p.add_argument("--stop-after-victories", type=int, default=None)
    p.add_argument("--stop-at-screen", default=None)
    batch = p.add_mutually_exclusive_group()
    batch.add_argument("--farm-investigation", action="store_true", help="直接进入刷调查等级模式：连续探索直到主页显示待扩充（动态开放上限，不写死80），跳过启动问答")
    batch.add_argument("--runs", type=int, default=None, help="直接指定探索次数，跳过启动问答；例如 --runs 1")
    p.add_argument("--investigation-cap", type=int, default=None, help="可选：手动设定账号调查等级封顶；默认读取主页待扩充角标动态判断")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


def doctor(cfg: RunConfig) -> int:
    print("StellaSoraMaa doctor（只检查，不发输入、不联网）")
    ok = True
    for mod in ("numpy", "PIL", "cv2", "rapidocr_onnxruntime"):
        try:
            __import__(mod)
            print(f"  [ok] {mod}")
        except Exception as e:
            print(f"  [!!] {mod}: {type(e).__name__}: {e}")
            ok = False
    try:
        import maa  # type: ignore
        print(f"  [ok] maa ({getattr(maa, '__version__', 'unknown')})")
    except Exception as e:
        print(f"  [!!] maa: {type(e).__name__}: {e}")
        ok = False
    print(f"  [i] root={ROOT}")
    print(f"  [i] options_file={getattr(cfg, '_options_path', None) or DEFAULT_OPTIONS_FILE}")
    print("  [i] 策略模式=完全离线（仅本地规则和本地 OCR，无网络功能）")
    print(f"  [i] target_depth={cfg.target_depth if cfg.target_depth is not None else '默认：当前已解锁最高'} risk={cfg.risk} self_evolve={'on' if cfg.self_evolve else 'off'} auto_equip={'on' if cfg.auto_equip else 'off'} fast={'on' if cfg.fast else 'off'} settle_cap={cfg.fast_settle}s wait_cap={cfg.fast_wait}s")
    print(f"  [i] authority={cfg.authority}（开局七种魔王权能之一；ask=启动时询问）")
    print(f"  [i] investigation_cap={('Lv.' + str(cfg.investigation_cap)) if cfg.investigation_cap is not None else '自动：主页“待扩充”角标'} OCR=rapidocr threads{cfg.ocr_intra_threads}/{cfg.ocr_inter_threads}")
    print(f"  [i] max_minutes={cfg.max_minutes if cfg.max_minutes is not None else '不启用'} max_steps={cfg.max_steps if cfg.max_steps is not None else '不启用'} batch_mode={cfg.batch_mode} runs={cfg.batch_runs} max_runs={cfg.batch_max_runs}")
    learning = LearningStore()
    learned_source = "runtime-sanitized" if LEARNED_FILE.is_file() else "bundled-v1.11.8"
    print(
        f"  [i] learned_rules={LEARNED_FILE} exists={LEARNED_FILE.exists()} "
        f"active_rules={len(learning.data.get('rules', []))} source={learned_source}"
    )
    print("doctor:", "READY" if ok else "MISSING_DEPENDENCIES")
    return 0 if ok else 2


def ask_depth_choice(input_fn=input, output_fn=print) -> int | None:
    """交互询问目标难度；回车返回 None，进入游戏后使用当前已解锁最高档。"""
    while True:
        raw = input_fn("本次探索目标难度（1-30；直接回车=当前已解锁最高）：").strip()
        if not raw:
            output_fn("[depth] 本次使用当前已解锁的最高难度。")
            return None
        try:
            n = int(raw)
        except ValueError:
            output_fn("请输入 1-30 的整数，或直接回车使用当前已解锁最高难度。")
            continue
        if 1 <= n <= 30:
            return n
        output_fn("难度范围是 1-30，请输入范围内的整数。")


def ask_authority_choice(input_fn=input, output_fn=print, default: str = DEFAULT_AUTHORITY) -> str:
    """启动时展示七种权能并返回规范官方名；直接回车保留原默认心怀宏伟。"""
    output_fn(authority_menu())
    while True:
        prompt = f"请选择本局魔王权能（输入1-7或名称；直接回车={default}）："
        try:
            raw = input_fn(prompt).strip()
        except EOFError:
            output_fn(f"[authority] 没读到交互输入，使用默认权能：{default}。")
            return default
        if not raw:
            return default
        a = resolve_authority(raw)
        if a is not None:
            output_fn(f"[authority] 本局魔王权能：{a.index}. {a.name}（{a.skill}）")
            return a.name
        output_fn("没有匹配到唯一权能，请输入 1-7 的数字或官方名称，例如：5 或 冠冕附身的魔王。")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    kwargs: dict = {}
    if args.depth is not None:
        if not 1 <= args.depth <= 30:
            print("[ERROR] --depth 必须在 1-30 之间", file=sys.stderr)
            return 2
        kwargs["target_depth"] = args.depth
    if args.risk is not None:
        kwargs["risk"] = args.risk
    if args.authority is not None:
        kwargs["authority"] = args.authority
    if args.max_steps is not None:
        kwargs["max_steps"] = args.max_steps
    if args.max_minutes is not None:
        kwargs["max_minutes"] = args.max_minutes
    for cli_field in ("screenshot_every_action", "allow_paid_refresh"):
        val = getattr(args, cli_field)
        if val is not None:
            kwargs[cli_field] = val
    if args.auto_equip is not None:
        kwargs["auto_equip"] = args.auto_equip
    if args.fast is not None:
        kwargs["fast"] = args.fast
    if args.self_evolve is not None:
        kwargs["self_evolve"] = args.self_evolve
    if args.team_preset_auto is not None:
        kwargs["team_preset_auto"] = args.team_preset_auto
    if args.team_preset_code:
        kwargs["team_preset_code"] = args.team_preset_code
    if args.team_preset_title:
        kwargs["team_preset_title"] = args.team_preset_title
    if args.stop_after_victories is not None:
        kwargs["stop_after_victories"] = args.stop_after_victories
    if args.stop_at_screen:
        kwargs["stop_at_screen"] = args.stop_at_screen
    if args.investigation_cap is not None:
        if args.investigation_cap <= 0:
            print("[ERROR] --investigation-cap 必须是正整数", file=sys.stderr)
            return 2
        kwargs["investigation_cap"] = args.investigation_cap
    if args.dry_run:
        kwargs["dry_run"] = True
    try:
        cfg = RunConfig.from_env(options_path=args.options, **kwargs)
    except OptionsError as exc:
        print(f"[ERROR] 配置错误：{exc}", file=sys.stderr)
        return 2
    apply_runtime_environment(cfg)
    if args.dry_run and cfg.authority == ASK_AUTHORITY:
        cfg.authority = DEFAULT_AUTHORITY
    if args.show_options:
        print(json.dumps({
            "options_file": getattr(cfg, "_options_path", None) or str(DEFAULT_OPTIONS_FILE),
            "effective": cfg.public_dict(),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.doctor:
        return doctor(cfg)
    if args.replay:
        rows = replay_decisions(args.replay, cfg)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                a = r["action"]
                pos = ""
                if a.get("x") is not None:
                    pos = f" @({a['x']},{a['y']})"
                print(f"{Path(r['file']).name}: {r['screen']} → {a['source']}:{a['kind']} {a['label']}{pos}")
        return 0
    # 真实运行：默认在控制台问“刷到满级 / 指定次数”；--runs 或
    # --farm-investigation 可直接回答（便于脚本调用）。非交互 stdin 读完时
    # 保持旧行为，只跑一局，不崩溃/不无限循环。
    plan: BatchPlan | None = None
    driver: MaaBackgroundDriver | None = None
    startup: StartupProbe | None = None
    if not args.dry_run:
        # v1.9：所有真实运行必须在任何问答/开局之前先做启动预检。
        # 先自动回到尖兵陷阵主页，再读取调查等级；不能仅探测当前帧，
        # 否则游戏停在主界面时会把“读不到”错当成需要刷取。
        driver = MaaBackgroundDriver(cfg.window_title, reconnect_every=getattr(cfg, "driver_reconnect_every", 6))
        startup = ensure_event_home(driver)
        if not startup.ok:
            # 预检失败时绝不能静默继续：尤其是显式 --farm-investigation，
            # 若把未知状态带进 run_batch，旧逻辑会误开一局。
            print(f"[开局检查] {startup.reason}；当前未能确认调查等级。为避免误开对局，本次已停止。请让游戏回到可识别的界面后重试。", flush=True)
            driver.close()
            return 2
        if cfg.team_preset_auto:
            # v1.10：等级预检之后、开局问答/任何战斗动作之前，先保证
            # 用户指定的收藏阵容已应用；异常时绝不把错误状态带进对局。
            preset = ensure_team_preset(
                driver,
                code=cfg.team_preset_code,
                title=cfg.team_preset_title,
                log=print,
            )
            if not preset.ok:
                print(f"[组队预设] 未能确认/应用「{cfg.team_preset_title}」：{preset.reason}；为避免用错阵容已停止，本次未开始对局。", flush=True)
                driver.close()
                return 3
        if args.farm_investigation:
            plan = BatchPlan(mode="farm", target_level=cfg.investigation_cap)
        elif args.runs is not None:
            if args.runs <= 0:
                print("[ERROR] --runs 必须是正整数", file=sys.stderr)
                return 2
            plan = BatchPlan(mode="count", target_level=cfg.investigation_cap, runs=args.runs)
        elif cfg.batch_mode == "farm":
            plan = BatchPlan(mode="farm", target_level=cfg.investigation_cap)
        elif cfg.batch_mode == "count":
            plan = BatchPlan(mode="count", target_level=cfg.investigation_cap, runs=cfg.batch_runs)
        else:
            try:
                state = startup.state or {}
                plan = ask_batch_plan(
                    cfg.investigation_cap,
                    current_level=state.get("level"),
                    current_expandable=state.get("expandable"),
                )
                if args.depth is None and cfg.target_depth is None:
                    cfg.target_depth = ask_depth_choice()
            except (EOFError, OSError):
                print("[batch] 没读到交互回答（非交互终端），本次默认执行 1 次探索；可用 --runs N 或 --farm-investigation 跳过询问。")
                plan = BatchPlan(mode="count", target_level=cfg.investigation_cap, runs=1)
        if cfg.authority == ASK_AUTHORITY:
            cfg.authority = ask_authority_choice()
    if driver is None:  # dry-run 不经过批处理问答，仍需驱动来截图/建议动作
        driver = MaaBackgroundDriver(cfg.window_title, reconnect_every=getattr(cfg, "driver_reconnect_every", 6))
    learning = LearningStore(enabled=cfg.self_evolve)
    try:
        if args.dry_run:
            paths = RunPaths.create()
            agent = AutomationAgent(driver, cfg, paths, learning=learning)
            res = agent.run()
            print("\n===== RESULT =====")
            print(json.dumps(res.to_dict() if args.json else {"ok": res.ok, "code": res.code, "reason": res.reason, "steps": res.steps, "run_dir": res.run_dir, "metrics": res.final_metrics, "timing": res.timing}, ensure_ascii=False, indent=2))
            return 0 if res.ok else 1

        def run_once(index: int):
            paths = RunPaths.create()
            agent = AutomationAgent(driver, cfg, paths, learning=learning)
            return agent.run()

        # 所有真实运行路径都必须先通过上面的 startup 预检。
        initial_level = startup.state
        outcome = run_batch(
            plan,
            initial_level=initial_level,
            run_once=run_once,
            get_level=lambda: probe_investigation_state(driver),
            safety_max_runs=cfg.batch_max_runs,
        )
    except KeyboardInterrupt:
        print("\n[interrupted] 用户中断；已保留日志与现场截图", file=sys.stderr)
        return 130
    finally:
        try:
            driver.close()
        except Exception:
            pass
    print("\n===== BATCH RESULT =====")
    if args.json:
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps({
            "ok": outcome.ok, "code": outcome.code, "reason": outcome.reason,
            "mode": outcome.mode, "completed_runs": outcome.completed_runs,
            "target_level": outcome.target_level, "final_level": outcome.final_level,
            "runs": [{k: r.get(k) for k in ("index", "ok", "code", "steps", "run_dir", "investigation_level_after", "metrics")} for r in outcome.runs],
        }, ensure_ascii=False, indent=2))
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
