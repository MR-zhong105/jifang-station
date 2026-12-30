# IIS 部署命令手册（Windows 10 专业版）

给用户时逐条给，每条附预期输出。所有命令在**管理员 PowerShell** 中执行（Win 键 → 输入 powershell → Ctrl+Shift+Enter）。

## 第 1 步：启用 IIS

```powershell
Enable-WindowsOptionalFeature -Online -FeatureName IIS-WebServerRole,IIS-WebServer,IIS-StaticContent,IIS-DefaultDocument -All
```

- 执行中可能提示是否重启：站点功能一般无需重启，回车选「否」即可。
- 预期输出：`Path : Online` 且无红色报错。
- 注意：学校统一管控的机器若被域策略拦，改用「控制面板 → 程序 → 启用或关闭 Windows 功能 → 勾选 Internet Information Services」图形界面方式。

## 第 2 步：建站点目录并放入文件

```powershell
New-Item -ItemType Directory -Force -Path "C:\inetpub\jifang"
```

然后手动把生成的 `index.html`（及配套文件）复制进该目录。**确认 `C:\inetpub\jifang\index.html` 存在**再进行下一步：

```powershell
Get-Item C:\inetpub\jifang\index.html
```

## 第 3 步：创建 IIS 站点

```powershell
New-Website -Name "JiFang" -PhysicalPath "C:\inetpub\jifang" -Port 80
```

- 预期输出：显示 Site State 为 Started。
- 若报「端口已被占用」：默认 IIS 首个站点占 80，先 `Get-Website` 看现有站点，改用 `-Port 8080` 并同步修改第 4 步和后续端口。
- 若报权限错误：`icacls "C:\inetpub\jifang" /grant "IIS_IUSRS:(OI)(CI)RX" /T`

## 第 4 步：防火墙放行 80 端口

```powershell
New-NetFirewallRule -DisplayName "JiFang-80" -Direction Inbound -Protocol TCP -LocalPort 80 -Action Allow -Profile Any
```

**坑：`-Profile Any` 不能省**——省略时规则可能只绑定单一网络配置文件，学生机仍连不上，且表象是「教师机 localhost 能开、学生机连不通」，极易误判为 IIS 问题。

## 第 5 步：记下教师机 IP

```powershell
ipconfig | findstr "IPv4"
```

预期输出形如 `IPv4 地址 . . . : 192.168.x.x`。这个地址就是学生机要访问的地址。

**坑：DHCP 重启换 IP**——学校机房教师机多由路由器 DHCP 分配，重启后 IP 可能从 .25 变成 .26，学生机书签全体失效。解决方案（二选一）：
1. 路由器管理页做 IP-MAC 绑定（推荐，一劳永逸）；
2. 教师机改手动固定 IP（需知道网关和 DNS，操作不当会断网，不熟勿改）。

## 第 6 步：本机自测

```powershell
Start-Process "http://localhost"
```

浏览器应显示站点首页。若显示 IIS 欢迎页而非站点首页：站点物理路径指错了，`Set-ItemProperty "IIS:\Sites\JiFang" -Name physicalPath -Value "C:\inetpub\jifang"` 修正（需先 `Import-Module WebAdministration`）。

## 学生机侧验证命令

```powershell
ping 192.168.x.x                                  # 教师机 IP，有回应 = 网络通
Test-NetConnection 192.168.x.x -Port 80           # TcpTestSucceeded : True = 站口通
```

然后浏览器打开 `http://192.168.x.x`。三关全过 → 部署成功。
