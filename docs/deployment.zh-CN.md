# YAM r16 部署教程

更新：2026-12-02。范围：现场 UI、数据 V3、VPN、Fable 5.2、GPT 6.2 Astra。以下命令是部署步骤说明，不是授权自动操作机器人。路径必须按实际机器修改。

## 1. 从私有仓库取得完整 r16

适用对象是已经能运行 YAM 评测、已有设备配置和模型环境的机器。不是从零安装，更不能把 `.196` 的标定、相机编号直接用于另一台 YAM。

```bash
# 使用获授权的 GitHub 账号；不要把 token 写进 URL。
git clone --branch r16-site-20261202 https://github.com/mayatutu/yam-r16-private.git yam-r16-release
cd yam-r16-release
git rev-parse HEAD
git status --short
```

固定标签 `r16-site-20261202` 包含现场 Client、Policy、UI、I2RT 及部署材料。源码维护分支 `codex/r16-stable`。不要只克隆两个上游仓库替代它：现场独立UI和上传集成并不全部在上游PR中。上游出处见根README，本仓库没有合并任何上游PR。

先核对源码清单（标准库即可，不启动设备）：

```bash
python3 - <<'PY'
import hashlib, json, pathlib
root = pathlib.Path('.')
manifest = json.loads((root / 'RELEASE-MANIFEST.json').read_text())
for name, expected in manifest['files'].items():
    assert hashlib.sha256((root / name).read_bytes()).hexdigest() == expected, name
print('Manifest OK:', len(manifest['files']), 'files')
PY
```

r16是此源码基线；数据V3是本项目的交付约定；LeRobot v3.0是数据容器格式。三者不是同一个版本号。后续实验候选不属于本标签。

## 2. 在现有机器旁准备候选

保留原运行目录。新增源码目录不包含数据、模型或整套环境的复制。先记录原服务的 `systemctl --user cat yam2-web yam2-gui yam2-policy`、环境Python路径、模型路径和实际配置位置；数据库使用SQLite一致性备份，不能直接在写入时复制单个db文件。

参照 `deployment/yam196/` 合并到**本机现有配置的副本**，放入仓库外私有目录。`.example` 保留了 `.196` 的真实路径，不能直接安装或批量盲替换。

| 配置项 | 升级处理 |
|---|---|
| client_root / PYTHONPATH / ExecStart | 指向本次release下的client、policy、ui和i2rt |
| client_python / Policy工作目录 | 沿用本机已验证环境；先核对模块实际导入路径 |
| robot_config / policy_config | 指向准备好的配置副本；UI与维护GUI可能读取不同配置，逐个核对 |
| CAN、相机、setup | 保留目标机器自己的实测值和标定 |
| database、eval_runs、飞书配置 | 保留目标机器现有数据路径；隔离测试另外使用临时数据库和模拟发送 |
| LLM/Router/飞书凭据 | 本机私有文件或UI配置，补齐REPLACE_LOCALLY占位符 |
| VLA启动命令和权重 | 继续指向本机现有模型环境、third_party与models |

现场依赖版本记录在 `deployment/yam196/installed-package-versions.json`，锁文件在client/policy目录；它们用于比较，不是直接把全部包强制安装的要求。`.196`沿用Python3.10，不因旧安装文档建议3.11就升级生产环境。需要新增依赖时，在隔离环境安装并测试，再安排切换，不对正在使用的venv执行pip升级或uv sync。

确保ffmpeg/ffprobe、RealSense、I2RT、UI/飞书发送器依赖齐全。Client环境可能有旧editable或.pth路径，服务的PYTHONPATH应优先载入此release。候选SDK已包含反馈改动，不必重复打补丁。G05需要本仓库的 `policy/configs/data/parts_meta/yam.yaml`，其他仓库外依赖见 [运行布局](runtime-layout.zh-CN.md)。

现场这份candidate没有上游 `client/web/app.py`；它提供的是独立 `ui/` 和维护GUI。涉及该上游web目录的测试不应当作现场UI验收通过，需另取匹配上游资源才能运行。

安装阶段不运行CAN重置、标零或回零，不构造机器人；切换前核对实际接口、YAML和Python，避免两个服务争抢设备。

## 3. 数据 V3 配置

在实际机器人配置的副本中合并：

```yaml
recording: true
roboeval_setup: /absolute/private/setup.json
roboeval_state_hz: 100
control_hz: 30
skip_upload: true
```

100Hz 是内部状态采集，交付是30Hz，不修改机器人底层控制频率。`skip_upload` 不能替代飞书开关、后台上传 timer 的隔离。

固定 PR 提供 setup 模板生成和校验模块；执行前核对当前版本是否包含该模块：

```bash
python -m colosseum_client.roboeval_setup /absolute/private/setup.json --template --config /absolute/private/robot.yaml
# 填入现场实测值、确认标定后再校验：
python -m colosseum_client.roboeval_setup /absolute/private/setup.json
```

禁止用测试夹具或其他机器的变换/夹爪映射冒充真实标定。SDK 应具有反馈 snapshot/history 能力，缺失时应在构造设备前拒绝。

交付约定：

- 每个 run 9 文件：1个数据 parquet、3个视频、5个 meta 文件；state/action 30Hz，视频640×480/30FPS。
- `action` 为策略目标；`sent_command` 是实际发送命令证据，完整策略动作块包括未执行尾部。
- 关节速度/力矩、末端位置/姿态、夹爪宽度/读数/命令等物理字段随包交付。
- effort 是左右第7电机带符号反馈力矩 N·m，不是指尖力，不补零，不虚构 holding。
- B6掉落/损坏/洒漏按不可变run ID保存，支持unknown/not-applicable；评分、偏好、反馈和难度保留。
- 原始高频数据留设备端，不额外放入训练交付目录。
- 连续RGB录制与depth推理组合仍不支持，应在设备构造前拒绝。
- 新包通常在 `<run>/lerobot`；已有旧包时写 `<run>/export_physical_30hz/lerobot`。新导出失败不能回退上传旧包。

## 4. 现场服务和 UI

| 用户级服务 | 用途 | 端口 |
|---|---|---|
| yam2-web | 现场UI、worker、历史和提交 | 8772 |
| yam2-gui | 维护GUI、Policy父进程 | 回环8770 |
| yam2-policy | 通过GUI激活Policy的oneshot | Policy回环8000 |

实际 Policy 由 `yam2-gui` 创建，因此代理必须传到这个父进程。仅给 `yam2-policy` 设置代理不够。

当前配置在 `/home/ai/yam-r16-site-integration-20261127/prepared-config`，包括 `client.production.yaml`、`policy.yaml`、`station.production.yaml`。数据和数据库仍使用原目录。不能用旧数据库覆盖新增记录。

站点最小结构，迁移时必须合并原有人员、场景、维护和飞书设置：

```yaml
robot: yam
client_root: /absolute/release/client
client_python: /absolute/client-venv/bin/python
robot_config: /absolute/private/client.yaml
policy_config: /absolute/private/policy.yaml
database: /absolute/private/data/yam2.sqlite3
preserve_failed_captures: true
task_difficulty_enabled: true
feishu_reporting_enabled: false
provider_urls:
  openai: https://api.openai.com/v1
  anthropic: https://api.anthropic.com/v1
```

隔离验收使用独立数据库、模拟设备和模拟发送，不允许两个实例争抢 CAN/相机。Python搜索路径须对应当前 client/src、policy/src、i2rt，不能意外导入旧包。

## 5. VPN 安装和自启动

使用用户提供的软件，安装包、账号、订阅和登录状态不入公开仓库。本次 Ubuntu22.04包为 `lmygfbapp-linux-speed-7.3.1-1794551323-ubuntu22.04-amd64.tar.gz`；默认包基线是Ubuntu24.04，不混用。

本次tar包SHA256：`32c1afeb79fd42a1c4492a6292f53bd9123da25d596c1ccf4e3a11eb939a16b9`。哈希标识所收文件，不是厂商签名认证。

```bash
sudo apt-get install --no-install-recommends libwebkit2gtk-4.1-0 libkeybinder-3.0-0
# 在独立目录解压tar包，保持全部lib/data/配套文件。
cd /absolute/vpn/com.lmspeed.clients.apex
LD_LIBRARY_PATH="$PWD/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ./apex
```

在Linux图形桌面启动，操作者自行登录并连接。普通代理模式即可，本次没有配置TUN。用 `ss -ltnp` 核对实际端口，本次为 `127.0.0.1:7890`。

`~/.config/autostart/yam-llm-vpn.desktop`：

```ini
[Desktop Entry]
Type=Application
Name=YAM LLM VPN
Exec=/usr/bin/env LD_LIBRARY_PATH=/absolute/vpn/com.lmspeed.clients.apex/lib /absolute/vpn/com.lmspeed.clients.apex/apex
Path=/absolute/vpn/com.lmspeed.clients.apex
Terminal=false
X-GNOME-Autostart-enabled=true
```

这是**登录图形桌面后自启动**。无人登录时联网、重启后自动连接、节点失效处理尚需实测，不承诺开机即无人值守联网，不为此擅自开启自动登录。

## 6. 为实际服务配置代理

分别在 `yam2-gui.service.d/95-llm-proxy.conf` 和 `yam2-web.service.d/95-llm-proxy.conf` 写入：

```ini
[Service]
Environment="HTTP_PROXY=http://127.0.0.1:7890"
Environment="HTTPS_PROXY=http://127.0.0.1:7890"
Environment="http_proxy=http://127.0.0.1:7890"
Environment="https_proxy=http://127.0.0.1:7890"
Environment="NO_PROXY=localhost,127.0.0.1,::1,192.168.1.196"
Environment="no_proxy=localhost,127.0.0.1,::1,192.168.1.196"
```

文件位于 `~/.config/systemd/user/`。NO_PROXY补齐目标Client/Policy/Router局域网地址；各HTTP库CIDR支持不同，包含明确IP更稳妥。本次脚本列入了所在网段明确地址。代理也影响这些进程其他外网请求，需检查Router、飞书等工作流。

备份、确认无评测/提交/录制后才运行：

```bash
systemctl --user daemon-reload
systemctl --user restart yam2-gui
systemctl --user start yam2-policy
systemctl --user restart yam2-web
systemctl --user is-active yam2-gui yam2-policy yam2-web
```

检查实际Policy进程继承代理，不能只检查unit文件。Client→Policy使用回环WebSocket、TLS或SSH隧道，不为传Key扩大未加密端口暴露范围。

## 7. Fable5.2 / GPT6.2 Astra 官网配置

保留Router公共身份字段，只合并本地backend_options。GPT公共名称与API名称不同：

| 项目 | Fable | GPT |
|---|---|---|
| 公共name | claude-fable-5-2 | gpt-6-2-astra |
| api_model | claude-fable-5-2 | gpt-6.2-astra |
| llm_endpoint | official | official |
| 官方API | https://api.anthropic.com/v1 | https://api.openai.com/v1 |

例如在现有GPT条目合并，不替换整段模型契约：

```yaml
name: gpt-6-2-astra
model_type: llm
endpoint: inprocess://inspect-agent
backend_options:
  llm_endpoint: official
  api_model: gpt-6.2-astra
```

原有robot_type、control_mode、限位、提示词和图像配置全部保留。YAM是双臂14维，不照抄Franka的8维/8Hz配置。公共url/revision/action_space/control_hz等按Router契约，公共url不等于官方API出口。

UI的 `provider_urls` 要显式设官方地址；旧逻辑会从model.url取中转地址，导致官网Key验证401。当前已修正。

通过UI保存官网Key，落在数据库同目录的 `llm-settings.json`：

```json
{"llm_api_keys":{"anthropic":"<官方Key>","openai":"<官方Key>"}}
```

真实文件权限0600，留在本机，不放命令行/日志/Git。`env:VARIABLE`是引用，必须确认Client/worker环境存在该变量，非空配置不等于有效Key。当前YAM按provider存Key，不等同于Franka专属 `llm_model_api_keys` 实现；需要多套同provider凭证时先适配。

现场Fable和Opus配置均为 `image_horizon: null`，用于保留图片历史，避免裁剪引发thinking签名问题。升级后仍需完成三轮以上图像/工具推理验证；历史官网鉴权200不能代替此项。不要修改thinking历史来掩盖错误。

## 8. 验收顺序

1. 代理端口存在，官方API无Key请求401只证明网络通。
2. UI“验证”显示openai/anthropic均Verified，历史现场已通过，目标机器需要重新验证。
3. 带有效Key只读查询两款正确模型ID，历史现场均200，目标账号仍须重新验证模型权限。没有因此自动推理。
4. 模拟设备走完整A/B创建、停止、失败重试、B6、评分、保存刷新、历史视频，模拟外部失败和重复提交。
5. 明确授权实机后监督A/B及正常停止/回零，验证设备互斥。模型查询200不是机器人安全验收。
6. 校验9文件、哈希、parquet形状/有限值、30Hz时间轴、视频完整解码、反馈来源及时间对齐、动作证据，并用官方LeRobot/PyAV读取图像/动作窗口。

策略步数、内部采样数、30Hz输出帧数不是同一计数，不要求recording-status.frames等于交付行数。

## 9. 飞书、Router和上传

飞书要求站点开关、发送器配置、设备场景选择及有效浏览器会话同时正确。原自动上传timer独立运行，隔离验收不能产生真实发送。

- Router评分：manifest submitted状态。
- 飞书：ui-feishu.json的sent、可信receipt和review-feishu.log。
- 数据包上传：上传器回执、manifest上传字段。页面“已提交”不代表数据已上传。

先定位eval ID再查错，不能把历史失败套用到新任务。飞书unknown先人工查表，不能盲目重复提交。

## 10. 切换、回退和当前限制

切换前备份源码/环境/服务/配置及一致性SQLite，检查无评测或提交任务，受控关闭预览，暂停自动上传timer。保留原8772/8770/8000关系，不自动开始评测。

这份仓库提供现场unit/drop-in及autostart/policy.py作为对照，不提供一键覆盖生产的脚本。迁移前逐条替换路径、核对环境文件和端口，保存将被修改的unit/drop-in；不直接覆盖整套systemd目录。

经操作者确认空闲和设备互斥后，按站点既有流程受控关闭预览/评测进程，再应用准备好的service定义，daemon-reload，启动维护GUI、Policy和现场UI。服务示例是8772/8770/8000关系；`yam2-policy`为oneshot，不能仅凭它active判定8000实际就绪。模型加载会占用资源，不自动开始评测。

回退时先停止候选的web/policy/gui并确认子进程退出，恢复此次替换前的unit/drop-in和配置，daemon-reload后启动原服务。必须精确撤销本次新增文件：例如撤去90-r16-site不会同时撤掉95-llm-proxy。保留新增评测数据，禁止以旧数据库覆盖新数据库；若候选修改数据库结构，先验证向后兼容再切换。

## 11. 这次建库的验证范围

本次只读取现场源码并整理Git基线，没有重新部署、启动模型/机器人或重新导出历史数据。UI Python在Windows上28项及10个subtests通过，2个fork测试不支持Windows；同版本Linux飞书测试11项通过，覆盖上述并发测试。JavaScript轮询测试通过。详见 [验证记录](validation.zh-CN.md)。

2026-12-02，Router取消旧10000帧限制后，7个原本上传失败但数据完整的评测、共14个run，已通过服务端逐一确认完成；每run仍为9文件/30Hz，没有为上传改格式。另7个采集不完整评测不能当作上传成功。此事实不代表所有历史数据都经重新验证。

已知相机异常、60秒推理超时仍须独立排查；“稳定基线”不是零故障承诺。VPN重启自动连接、完整浏览器故障矩阵、整机恢复和目标机器实机验收未在本次建库中重做。不得以API保存成功替代浏览器保存和刷新验收。

私有仓库同样不保存真实凭据、VPN登录、飞书会话、数据库、日志、模型或评测数据。Git负责源码版本；这些运行资产沿用站点独立管理。本次不删除原机器任何备份或依赖目录。
