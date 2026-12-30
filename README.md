# 主机安全纳管与 CMDB

本机桌面 App：每周五主机安全周检、亚信信舱迁移进度、CMDB 资产台账。数据只存在本机 SQLite，不联网。

## 安装（Mac）

需要 Xcode 命令行工具（`xcode-select --install`）和 Python 3.9 以上。

```sh
cd ~/Code/tools/host-sec-ops
./app/build.sh
```

脚本会先跑单元测试，再编译并安装到 `~/Applications/主机安全纳管与CMDB.app`。重装只替换 App，不动数据。

不打包也能用：`python3 -m server.main`，然后在浏览器打开输出的地址。

## 切到真实数据

1. 打开 App，在「数据与初始化」底部切到**测试库**，用样例或真实文件试一遍。
2. 切回**生产库**，把历史文件一起拖入：主机纳管台账、迁移进度台账、迁移排期表、全量资产汇总、排除名单 `.txt`。
3. 核对预览里的行数，确认入库。

历史台账只能导入空库；排期表、CMDB、排除名单之后可以随时更新。

| 内容 | 位置 |
|---|---|
| 生产库 | `~/Library/Application Support/HostSecOps/prod/` |
| 测试库 | `~/Library/Application Support/HostSecOps/test/` |
| 自动备份 | 各库目录下的 `backups/`，每次导入前生成，不自动清理 |
| 运行日志 | `~/Library/Logs/HostSecOps/server.log` |

要换位置，可用 `python3 -m server.main --data-dir 目录`。

## 每周五

把主机列表 `.zip`（或两张 `.xlsx`）和云上安骑士导出一起拖进首页，看预览，确认入库，复制周报。

- 检查日期取主机列表里最晚的在线日期，云上数据日期取文件名，两者都能在预览里改。
- 同一天可以重导，会先退回导入前的状态再重算；手填内容保留。
- 不能补导比最新一期更早的日期。

## 口径

- **云下盲区**：云下、开发测试、香港服务器中，CMDB 未注明下线或离线、且任一 IP 都不在信舱和安全狗里的。
- **云上盲区**：CMDB 标「在线」的云上服务器中，安骑士未见、离线或已关机的。
- **云上异常**：`客户端状态` 不是 `online`，或 `服务器状态` 不是 `Running`。两者都有时记为关机。
- **待确认下线**：原来在线、但新导入的同类 CMDB 表里没有的资产，在单机档案里人工确认。
- 多台机器共用的 IP（如容器网段）不用于关联。

## 测试

```sh
python3 -m unittest discover -s tests
```

样例验收默认读 `/work/code/tools/host-sec-dev-kit/sample_data`，其他位置用 `HOSTSEC_SAMPLES=目录` 指定；没有样例时自动跳过。装了 openpyxl 会优先用它，没装就用标准库。
