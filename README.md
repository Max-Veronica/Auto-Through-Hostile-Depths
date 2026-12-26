# Auto-Through-Hostile-Depths

《星塔旅人》「尖兵陷阵」的 Windows 后台辅助工具。

> 请先读随包附带的 [`请先阅读-作者的话.txt`](请先阅读-作者的话.txt)。其中记录了对使用场景、难度、窗口和分辨率的要求。

## 快速开始

**运行环境：** Windows 10/11 x64；已安装并打开 PC 版游戏「星塔旅人」。建议按说明使用窗口化 1600×900（后台截图会归一化为 1280×720 供识别）。

1. 把整个文件夹解压/保留在同一个目录，不要只复制启动脚本或随意移动 `runtime`。
2. 正常进入游戏并停留在任意可识别页面即可，例如主界面、玩法菜单或「尖兵陷阵」主页。
3. 双击 `start_stella_sora_maa.cmd`。程序会先用后台截图把你带回「尖兵陷阵」主页，读取当前调查等级和上限；然后检查并应用组队预设，最后才询问本局设置。
4. 跟随命令行提示选择次数、难度和魔王权能即可。停止程序可关掉 CMD 窗口或按 `Ctrl+C`。

常用命令（在项目文件夹打开终端）：

```bat
start_stella_sora_maa.cmd --doctor
start_stella_sora_maa.cmd --show-options
start_stella_sora_maa.cmd --runs 1 --depth 11 --authority 4
start_stella_sora_maa.cmd --farm-investigation --depth 11 --authority 4
```

- `--runs 1`：只探索一次。
- `--farm-investigation`：按当前已解锁最高难度反复刷调查等级，直到主页显示满级/待扩充；上限动态识别，不写死等级。
- `--depth 1..30`：目标难度；交互时直接回车使用当前已解锁最高难度。
- `--authority 1..7|名称`：七种开局魔王权能任选；交互时直接回车使用「心怀宏伟的魔王」。
- `--dry-run`：只截一帧、识别并打印建议，不点击。
- `--self-evolve` / `--no-self-evolve`：开启或关闭本地规则自学习记录。

## 设置

所有日常设置都在 [`stella_sora_options.toml`](stella_sora_options.toml)，每项都有中文注释。可用记事本修改，下次启动生效；优先级为内置默认 < TOML < 本次命令行参数。查看实际生效值用 `--show-options`。

## 开局预检

真实运行（非 `--dry-run`）在任何问题之前完成三步：

1. **定位游戏页面**：识别主界面/玩法菜单/深度选择等已知页面，后台自动回到「尖兵陷阵」主页。
2. **读取调查等级**：根据主页等级与满级角标判断；主页读不清时只等待重拍，不会静默开新局。
3. **检查组队预设**：打开「组队策略 → 收藏」确认目标阵容是否已收藏并应用；没有则尝试用配置的分享码导入再应用。失败就停止，不会带着错误阵容开局。

任何一步失败都不会继续提问或自动开打。预检输出会说明当前等级、是否满级以及阵容检查结果。

## 输出与隐私

- 运行记录仅保存在本地：结构化事件/状态在 `data\runs\<时间>\`，关键画面证据在 `data\evidence\<时间>\`，程序没有任何上传行为。
- 可选本地经验表：`data\learned_rules.json` 与 `data\自动程序现场经验.md`；只记录程序自己见过的画面签名、动作和结果。
- 想重新开始干净记录可退出程序后删除自己生成的 `data` 文件夹；不会删除游戏数据。
- 发布包不包含开发机路径、账号 UID、个人截图、历史日志或访问凭据；原文是用户明确提供并要求随包附带的内容。

## 目录结构

```text
start_stella_sora_maa.cmd        一键启动
请先阅读-作者的话.txt             随包说明（原文）
README.md                        本说明
LICENSE                          MIT 许可
THIRD_PARTY_NOTICES.md           第三方组件与许可说明
stella_sora_options.toml         离线总控配置
stella_sora_maa.py               入口
runtime_bootstrap.py             加载自带运行环境
StellaSoraMaa/                   感知、账本、离线策略、预热与后台循环
tools/                           后台 Win32/Maa 驱动与 OCR 命令行工具
runtime/python/                  自带的 Python 3.12 与 MaaFramework/NumPy
runtime/pydeps/                  RapidOCR、ONNX Runtime、OpenCV、Pillow 等
tests/                           离线发布回归测试（可选）
```

## 功能概览

- 后台截图、点击、拖拽、后台文本输入，不抢占前台鼠标键盘；被最小化到任务栏时短暂恢复再真正最小化。
- 节点经营：按预设阵容找牌、买经验、卖冗余、换人、主动升星和刷新；3-7 最后冲刺只买预设九人/可用战力，余额低于 5 金立即准备决战。
- 全队羁绊与三人主战/六人后援站位评估；角色、羁绊和别名表按游戏图鉴核对。
- 祝福读取、品质与风险手册、弱卡刷新、幸运骰子优先、只点真实可用选项、灰锁/失效项换选。
- 开局七种魔王权能识别与选择；1–30 难度、锁定档位顺延并提醒；调查上限动态判断。
- 祝福/商店自动防护：遇到「禁止刷新」或连续无变化即停手，避免对无效按钮循环。
- 自动装备：右侧现成装备检测后拖给主战；素材拖拽→选择铸造方向→装备归属确认；每人最多三件，满后顺延。
- 战斗失败不会当终局；只有真正的终盘结算才结束一局。日志按节点汇总采购、升星、装备、选择和胜负。

## 测试

在项目根目录用自带解释器运行：

```bat
runtime\python\python.exe -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```

测试不操作游戏窗口。

## 许可

本项目代码以 MIT 许可发布，详见 [`LICENSE`](LICENSE)。自带运行环境的第三方组件和各自许可见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 及包内 `dist-info`/`LICENSE` 文件。
