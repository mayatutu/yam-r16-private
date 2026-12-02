# 现场路径和仓库外依赖

核对日期：2026-12-02。已配置评测服务的源码根为 `/home/ai/yam-r16-site-integration-20261127/candidate`，包含client/policy/ui/i2rt。原目录仍提供环境、数据与模型，不能因Git已保存源码就删除原目录。

| 依赖 | 当前实际路径/说明 |
|---|---|
| Client Python | `/home/ai/colosseum-client/.venv/bin/python`；candidate/client/.venv指向它 |
| Policy主环境 | `/home/ai/colosseum-policy-server/.venv` |
| 模型权重 | `/home/ai/colosseum-policy-server/models` |
| 模型外部实现 | `/home/ai/colosseum-policy-server/third_party` |
| 数据、上传收据 | `/home/ai/colosseum-client/local/eval_runs`、`local/auto-upload` |
| 现场数据库 | `/home/ai/colosseum-unified-ui-yam2/data/yam2.sqlite3` |
| UI保存的LLM凭据 | `/home/ai/colosseum-unified-ui-yam2/data/llm-settings.json`，不入库 |
| CLI凭据 | `/home/ai/colosseum-client/local/llm-keys.env`及本地账号环境文件，不入库 |
| 实际Policy配置 | `/home/ai/yam-r16-site-integration-20261127/prepared-config/policy.yaml` |
| 生产设备配置 | 同目录`client.production.yaml` |
| UI配置 | 同目录`station.production.yaml` |
| 真实setup原路径 | `/home/ai/yam2-roboeval-p2p3-20261116-e1420d78f8/prepared-setup/setup.yam2.json` |
| VPN程序 | `/home/ai/yam-r16-vpn-20261127/app/com.lmspeed.clients.apex` |
| 飞书环境 | `/home/ai/colosseum-feishu-venv`；浏览器登录资料另外保留 |

注意：station配置的policy_config仍引用原目录的 `local/local-runtime-yam-agent-joint.yaml`，维护GUI真正启动Policy则使用prepared-config/policy.yaml。迁移时必须逐个核对调用方，不能改一个文件后假定全部生效。

Client环境的`.pth`仍引用`/home/ai/i2rt`和原Client源码；Policy环境也有原源码editable路径。服务drop-in通过PYTHONPATH优先加载candidate代码。不要在未核对导入路径时删除原目录。

## 模型部署

LLM不保存本地权重。适配器为`policy/src/colosseum_policy_server/backends/inspect_agent.py`；实际Agent安装在Policy主环境的`inspect_robots_agent`和`inspect_robots`。源版本见policy/pyproject.toml固定Git引用；包版本见deployment/yam196/installed-package-versions.json。

| 本地VLA | models下权重目录 | Policy根下独立环境 | HTTP端口 |
|---|---|---|---|
| MolmoAct2 | MolmoAct2-BimanualYAM | .venv-molmoact2-yam |8202|
| GR00T | GR00T-N1.7-MolmoAct2-YAM | .venv-groot-yam |8203|
| pi05 | pi05-MolmoAct2-YAM | .venv-pi05-yam |8204|
| G05 | G05-MolmoAct2-YAM | .venv-g05-yam |8205|
| LingBot | lingbot-vla-v2-6b-molmoact2-yam/checkpoints/global_step_40000/hf_ckpt | .venv-lingbot-yam |8206|

G05还依赖Galaxea源码、processor和parts_meta/yam.yaml。GR00T、LingBot、pi05分别需要配置中的基座/processor/tokenizer，不能只复制微调权重。模型revision、launch命令和参数见脱敏policy.yaml.example，保持现场已验证版本，不为了文档建议升级生产环境。

Dream是独立远端服务：SDK通过Policy主环境的yam2_dreamlabs_sidecar.pth载入 `/home/ai/.local/share/yam2-dreamlabs/releases/20261110-v1/python`，版本dreamlabs-client 1.1.3，配置checkpoint为dreamlabs/dream-1-beta。SDK安装包和Dream凭据不在此仓库；迁移时需另行配置。

yam2-web是8772现场UI；yam2-gui是8770维护/Policy监督入口；yam2-policy是通过维护GUI启动Policy的辅助服务，实际推理端口8000。独立yam-joint采集服务不属于本仓库，不能同时占用同一组设备。
