# 故障排除顺序（学生机打不开站点时）

按顺序查，**不要跳步**。80% 的故障是第 1 条。

## 1. 教师机 IP 是不是现在的（最高频）

DHCP 重启会换 IP。教师机上重新执行：

```powershell
ipconfig | findstr "IPv4"
```

拿**当前输出**的地址让学生机访问，不要用记忆中的旧地址。若 IP 变了，学生机书签全改新地址；根治方案见 deployment-commands.md 第 5 步的 IP-MAC 绑定。

## 2. 端口通不通

学生机上执行：

```powershell
Test-NetConnection 教师机当前IP -Port 80
```

- `TcpTestSucceeded : True` → 网络和端口都通，问题在站点本身，跳到第 4 条。
- `False` → 继续第 3 条。

## 3. 防火墙

教师机上确认规则存在且启用：

```powershell
Get-NetFirewallRule -DisplayName "JiFang-80" | Select-Object Enabled,Profile
```

- 显示 `Enabled : False` 或报「找不到」→ 重建规则（**必须带 `-Profile Any`**）：

```powershell
New-NetFirewallRule -DisplayName "JiFang-80" -Direction Inbound -Protocol TCP -LocalPort 80 -Action Allow -Profile Any
```

- 症状特征：教师机 localhost 能打开、学生机连不通 → 十有八九是这条（缺 `-Profile Any` 或规则没建）。

## 4. IIS 站点状态

```powershell
Get-Website | Select-Object Name,State,PhysicalPath
```

- `State` 不是 `Started` → `Start-Website -Name "JiFang"`。
- `PhysicalPath` 不是站点目录 → 按 deployment-commands.md 第 6 步改指。

## 5. 端口监听确认

```powershell
Get-NetTCPConnection -LocalPort 80 -State Listen | Select-Object LocalAddress,State
```

有 `0.0.0.0:80` 监听才对。没有 → IIS 站点没起来或端口被占（`Get-Website` 看是否有别的站点占了 80，可换 8080 端口，同步改防火墙规则和学生机访问地址为 `http://IP:8080`）。

## 6. 学生机能 ping 但浏览器打不开

- 检查学生机浏览器是否被电子教室软件设置了首页锁定/代理 → 学生机浏览器用无代理模式。
- 教师机网页文件缺失：确认 `C:\inetpub\jifang\index.html` 存在。
- 访问地址漏了 `http://`：让学生机地址栏完整输入 `http://教师机IP`。

## 判断口诀

> 学生机打不开 → 先核 IP（八成是它）→ 再测端口 → 再查防火墙 → 最后看 IIS 状态。
