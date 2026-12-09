# wrong-turn-check（弯路检查）

**English.** A skill for coding agents: when a task drags on, the same fix keeps failing round after round, or you suspect you're going down a wrong path, a **read-only cold agent** (`wrong-turn-detector`) independently reviews the raw operation trail and judges among four outcomes — continue, simplify, turn around, or insufficient evidence — naming the assumption the path rests on and whether it was ever verified. The package contains the skill instructions (`SKILL.md`), a checklist of recurring wrong-turn patterns (`references/`), the subagent definition (`agents/`), and two Python verification scripts (`scripts/`, standard library only). Requirements: an agent host that supports custom subagents (e.g., ZCode) and Python 3. Docs are in Chinese.

一个给编码 agent 用的「弯路检查」技能：任务做了很久还没做完、同一个问题修了几轮还在、同一条命令反复失败、或者你开始怀疑自己在绕远时，让一个**只读的冷 agent**（`wrong-turn-detector`）从外面独立判断这条路该继续、简化、转向，还是证据不足没法判断——并指出这条路靠哪个假设撑着、验证过没有。

它和评审流程不是一回事：不开帖、不投票、不改代码；一个 agent、一次、只读。触发靠用户，主 agent 最多在明显反复失败时提议一句，不许自己悄悄发起。拿不准时默认「继续」——误报会让用户扔掉真进度。

## 包内文件

| 文件 | 用途 |
|---|---|
| `SKILL.md` | 技能说明书：触发条件、材料整理规矩、调用步骤、结果核验办法 |
| `references/wrong-turn-patterns.md` | 弯路模式清单（每条含「看到什么该怀疑」与「什么情况其实正常」两面） |
| `agents/wrong-turn-detector.md` | 冷 agent 的定义（只读；声明工具为 Read / WebFetch / WebSearch，宿主运行时另注入回话、读网页两个只读通道——见 `SKILL.md`） |
| `scripts/rollout_extract.py` | 从 agent 的原始调用记录只读导出「它实际读了什么」（`evidence` / `timeline` 模式） |
| `scripts/loaded_definition_v2.py` | 核对冷 agent 实际加载的定义与定义文件是否一致（`PREFIX_OK` / `TRUNCATED` / `DIVERGED` 三种结论） |

## 安装（以 ZCode 为例）

1. 把 `SKILL.md` 和 `references/` 放进技能目录（如 `.agents/skills/wrong-turn-check/`）。
2. 把 `agents/wrong-turn-detector.md` 放进 subagent 定义目录（如 `.zcode/agents/`），**新开会话**后生效；调用时 `subagent_type: wrong-turn-detector`。定义里的 `model:` 行默认已注释——按你所在宿主可用的模型自行填写，不填则用宿主默认模型。
3. 两个脚本已在本包 `scripts/` 目录里，跟着技能目录走，**不必拷贝**（只有换了目录布局，才需要同步改 `SKILL.md` 里的那两处脚本路径）。只需 Python 3 标准库，无第三方依赖。

## 运行期产物（不进本仓库）

检查的材料（`cases/`）与运行日志（`log.md`）按说明书写在**工作区**的 `_tmp_audit/wrong-turn-detector/` 下（运行期产物只有这两样；`scripts/` 里的脚本留在本包内、不进那个目录）——该目录不属于本仓库，也不要把它公开：原始操作记录里可能出现凭据与本机信息（说明书内置了「凭据换 `<已隐去>`」的隐去规则，`.gitignore` 也已排除）。

## 设计要点（改 SKILL.md 之前先读它）

- **触发靠人，不靠主 agent 自己**——走弯路的人恰恰觉得自己每一步都在推进。
- **冷 agent 必须只读**：诊断的人不能同时是执行的人。
- **先读原始证据，后读主 agent 的自我说明**，后者标「未经验证」。
- **材料外查证受限**：只许核实材料里已出现的说法，最多 5 个问题、每个 3 处，搜索词和网址不带本机信息。
- **材料别贪多**：以最近 40 次调用为上限；「证据不足」占大半时先改材料整理，别改冷 agent。
