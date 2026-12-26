# 讲解版：AWS g7e.48xlarge 架构 vs NVIDIA RTX PRO Server 裸金属——同样 8 卡 RTX PRO 6000，拓扑差在哪

> **一句话结论**：两种机器的 GPU 相同，PCIe 树的形状也相同，都是 4 颗 switch、每颗挂 2 GPU。差别只有两处：每颗 switch 下挂几张网卡，以及管理、存储、虚拟化由谁来负责。
>
> | | 网卡配置 | 东西向总带宽 | 管理 / 存储 / 虚拟化 |
> |---|---|---|---|
> | 裸金属 RTX PRO Server | 每 GPU 1 张 400G | 3.2T | BF3 管带外 |
> | g7e.48xlarge | 每 2 GPU 共享 1 个 400G EFA | 1.6T | Nitro v6 管 ENA、EBS、虚拟化 |
>
> 对业务的影响：
> - **单机推理、TP≤2**：两者基本等价。
> - **多机训练、PD 分离**等吃东西向带宽的场景：g7e 每 GPU 的网络带宽约为裸金属的一半。

---

## 1. 两张图

### 1.1 RTX PRO Server 裸金属

本图基于 MGX 参考设计，依据现场拓扑图脱敏重绘。

![RTX PRO Server 拓扑](assets/rtxpro-server-topology.png)

### 1.2 AWS g7e.48xlarge

本图依据官方规格推断，虚线部分有待上机核实。

![g7e.48xlarge 拓扑](assets/g7e-topology.png)

- **可编辑版**：[`assets/g7e-topology.drawio`](assets/g7e-topology.drawio)。以下三种方式都能打开：
  - app.diagrams.net → Open from Device
  - draw.io Desktop
  - VS Code 的 Draw.io Integration 插件
- 飞书画板不能直接导入，需要先导出 PNG 或 SVG。

---

## 2. 逐层对照

| 层 | RTX PRO Server 裸金属 | g7e.48xlarge | 确认情况 |
|---|---|---|---|
| CPU | 双路 AMD EPYC 9555 / 9575F（Zen 5），xGMI 4 × x16 | Intel Xeon Emerald Rapids，192 vCPU，UPI | ✅ 型号和 vCPU 数已确认；双路为推断 |
| 内存 | 2 × 768 GB DDR5-5600 | 2 TiB | ✅ |
| GPU | 8 × RTX PRO 6000 BSE（GB202，96 GB GDDR7），无 NVLink | 同左 | ✅ |
| PCIe 扇出 | 4 × CX-8 SuperNIC，内含 48 lane Gen6 switch；上行 Gen5 x16（EPYC 只支持 Gen5） | 4 颗 PCIe switch，型号未公开 | 推断，依据是 8 GPU : 4 网卡 : 4 NVMe 的比例 |
| 每颗 switch 下挂 | 2 GPU + 2 × 400G 网卡 | 2 GPU + 1 × EFA 400G | 推断 |
| 东西向网络 | 8 × 400G = **3.2 Tbps**，RoCE / IB | 4 × 400G = **1.6 Tbps**，EFA（SRD） | ✅ |
| GPUDirect RDMA | ✅（CX-8） | ✅（EFAv4，Nitro v6） | ✅ |
| 南北向 / 管理 | BF3 DPU 2 × 200G，挂在 CPU0 | Nitro v6（ENA / EBS / 虚拟化） | ✅ |
| 本地盘 | 2 × 3.84 TB U.2，另有 2 个空盘位 | 4 × 3.8 TB NVMe 实例存储 | ✅ 容量已确认；挂载位置待查 |
| 形态 | 裸金属 | Nitro 虚拟机，目前没有 metal 规格 | ✅ |

**打个比方**：两台机器像户型相同的两套房，都有 4 个房间（switch），每间住 2 个人（GPU）。
- 裸金属：每人一部专线电话（400G）。
- g7e：每个房间只有一部电话，两人合用。门禁、水电、快递（虚拟化、EBS、ENA）由物业（Nitro）统一负责。

---

## 3. 对 GPU 通信的影响

### 3.1 单机内 P2P

两种机器都没有 NVLink，GPU 之间只能走 PCIe。在 `nvidia-smi topo -m` 中，GPU 间的距离分为三级：

| 关系 | topo 标记 | 路径 | 速度 |
|---|---|---|---|
| 同一颗 switch（GPU0↔GPU1） | PIX | 只经过 switch | 最快 |
| 同 CPU、不同 switch（GPU0↔GPU2） | NODE | 经过 CPU Root Complex | 次之 |
| 跨 CPU（GPU0↔GPU4） | SYS | 经过 xGMI / UPI | 最慢 |

- **g7e 的额外风险**：有一线反馈称，P2P 只在同一颗 switch 内可用，跨 switch 时会退回 SHM（经主机内存中转）。AWS 文档没有提到这一点，需要实测。
- **部署建议**：
  - 优先用 **TP=2**，让同一颗 switch 下的两张卡组成一对，再用多副本或 PP 扩展。
  - TP=8 的 all-reduce 会落到 SHM 或 SYS 路径，性能明显下降。

### 3.2 跨机

| | 裸金属 | g7e.48xlarge |
|---|---|---|
| 每 GPU 网络带宽 | 400G | 约 200G（2 GPU 共享 1 个 EFA） |
| GPU 与网卡的对应 | 1:1，都在同一 switch 下（PIX） | 2:1，同一 switch 下的两张 GPU 共用 1 个 EFA |
| 影响 | 多机 all-reduce、KV 传输带宽充足 | 多机训练和 PD 分离的 KV 传输，带宽约减半 |

- **算个例子**：PD 分离时，4K prompt 的 KV 约 1.3 GB（Llama-70B）。按 400G 传输约需 26 ms，按 200G 约需 50 ms。
- **MLA 模型**（如 DeepSeek-V3）的 KV 小得多，受这一差距的影响也小。
- 测试方案见 [g7e PD 分离测试](g7e-pd-disagg-test/README.md)。

---

## 4. 选型结论

| 场景 | 建议 |
|---|---|
| 单机推理（单卡或 TP≤2，多副本） | 两者基本等价。g7e 可以按需起停，也不用维护硬件，更划算 |
| 单机 TP=4/8 的大模型 | 两者都受 PCIe 限制。用 g7e 时要先确认跨 switch P2P 是否可用 |
| 多机训练、PD 分离、大规模 EP | 裸金属每 GPU 带宽是 g7e 的两倍。在 AWS 上需要更高带宽可以考虑 P 系列（NVLink + 3.2T EFA） |
| 需要 BF3 做存储卸载或多租户隔离 | 选裸金属。g7e 上这部分功能由 Nitro 承担，对用户不可见 |

---

## 5. 上机核对清单（针对 g7e 的推断项）

```bash
nvidia-smi topo -m        # PIX 分组、EFA/NVMe 所在组、NODE vs SYS
nvidia-smi topo -p2p r    # 跨 switch P2P 是否 OK
lscpu | grep -E "Socket|NUMA|Model name"
lspci -tv                 # PCIe 树：switch 数量、每颗下挂设备
fi_info -p efa | grep -c domain   # EFA 设备数
# NCCL 日志出现 via NET/Libfabric/<n>/GDRDMA 即 GDR 生效
```

核对完成后，把图中的虚线框和“推断”标注改成实测结果。

---

## 6. 资料来源

- `aws ec2 describe-instance-types --instance-types g7e.48xlarge g7e.24xlarge`
- AWS G7e 产品页和发布博客
- EC2 文档：支持 EFA 的实例类型（Nitro v6 / EFAv4，支持 RDMA read/write）
- NVIDIA RTX PRO 6000 Blackwell Server Edition 产品页
- NVIDIA ConnectX-8 SuperNIC 技术博客
- RTX PRO Server 拓扑参考了现场图纸。本文中的图为**脱敏重绘**，只保留拓扑信息，已去掉原图的水印、人员信息和来源链接。
