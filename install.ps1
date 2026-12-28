# pixel-office 技能安装脚本（Windows PowerShell）
# 用法：powershell -ExecutionPolicy Bypass -File install.ps1 <工具> [-Force]（工具见 ValidateSet）
# 行为：把技能装到对应客户端的技能目录；已存在且是 git 仓库则 pull 更新；
#       已存在但不是 git 仓库时提示确认（-Force 直接备份后重装）。
param(
  [Parameter(Mandatory = $true)][ValidateSet("claude","codex","workbuddy","codebuddy","antigravity","openbot","deepseek","cursor","gemini","qwen","qoder","opencode","cline","trae","kimi","copilot","other")][string]$Tool,
  [switch]$Force
)
$ErrorActionPreference = "Stop"
# 技能仓库地址：默认官方仓库（示例）；自建部署 fork 后用环境变量
# PIXEL_OFFICE_SKILL_REPO=<你的技能仓库地址> 覆盖，或以控制台向导指令为准。
# 注意：技能不内置 Hub 服务器地址，接入哪个 Hub 由向导指令的 join --hub 决定。
$RepoUrl = if ($env:PIXEL_OFFICE_SKILL_REPO) { $env:PIXEL_OFFICE_SKILL_REPO } else { "https://github.com/alvindingpeng/pixel-office-skill" }
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HomeDir = $env:USERPROFILE

switch ($Tool) {
  "claude" { $Dest = Join-Path $HomeDir ".claude\skills\pixel-office" }
  "codex" {
    if ($env:CODEX_HOME) {
      if ($env:CODEX_HOME -match "skills$") { $Dest = Join-Path $env:CODEX_HOME "pixel-office" }
      else { $Dest = Join-Path $env:CODEX_HOME "skills\pixel-office" }
    } else { $Dest = Join-Path $HomeDir ".agents\skills\pixel-office" }
  }
  "workbuddy" { $Dest = Join-Path $HomeDir ".workbuddy\skills\pixel-office" }
  "codebuddy" { $Dest = Join-Path $HomeDir ".codebuddy\skills\pixel-office" }
  "antigravity" { $Dest = Join-Path $HomeDir ".gemini\config\skills\pixel-office" }
  "openbot" { $Dest = Join-Path $HomeDir ".agents\skills\pixel-office" }
  "other" { $Dest = Join-Path $HomeDir ".agents\skills\pixel-office" }
  "deepseek" { $dsh = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $HomeDir ".dsh" }; $Dest = Join-Path $dsh "skills\pixel-office" }
  "cursor" { $Dest = Join-Path $HomeDir ".cursor\skills\pixel-office" }
  "gemini" { $Dest = Join-Path $HomeDir ".gemini\skills\pixel-office" }
  "qwen" { $Dest = Join-Path $HomeDir ".qwen\skills\pixel-office" }
  "opencode" { $Dest = Join-Path $HomeDir ".config\opencode\skills\pixel-office" }
  "cline" { $Dest = Join-Path $HomeDir ".cline\skills\pixel-office" }
  "trae" { $Dest = Join-Path $HomeDir ".trae\skills\pixel-office"; Write-Host "提示：TRAE 国内版技能目录为 ~/.trae-cn/skills/pixel-office，请按版本确认。" }
  "kimi" { $Dest = Join-Path $HomeDir ".kimi-code\skills\pixel-office" }
  "copilot" { $Dest = Join-Path $HomeDir ".copilot\skills\pixel-office" }
  "qoder" {
    $Dest = Join-Path $HomeDir ".qoder\skills\pixel-office"
    Write-Host "提示：Qoder 技能目录未核实，默认装到 $Dest；若技能没被发现，请查 Qoder 官方文档后移动目录。"
  }
}

function Install-FromLocal {
  New-Item -ItemType Directory -Force -Path (Join-Path $Dest "scripts") | Out-Null
  Copy-Item (Join-Path $ScriptDir "SKILL.md"), (Join-Path $ScriptDir "INSTALL.md") $Dest -Force
  Copy-Item (Join-Path $ScriptDir "scripts\office.py") (Join-Path $Dest "scripts") -Force
}
$HasLocal = (Test-Path (Join-Path $ScriptDir "SKILL.md")) -and (Test-Path (Join-Path $ScriptDir "scripts\office.py"))

if (Test-Path (Join-Path $Dest ".git")) {
  Write-Host "已存在且是 git 仓库，更新中：$Dest"
  git -C $Dest pull --ff-only
} elseif (Test-Path $Dest) {
  if (-not $Force) {
    $ans = Read-Host "目标已存在：$Dest`n覆盖安装？旧目录会备份为 pixel-office.bak-<时间戳> [y/N]"
    if ($ans -ne "y" -and $ans -ne "Y") { Write-Host "已取消。"; exit 1 }
  }
  Move-Item $Dest "$Dest.bak-$(Get-Date -Format yyyyMMddHHmmss)"
  if ($HasLocal) { Install-FromLocal } else { git clone $RepoUrl $Dest }
} else {
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Dest) | Out-Null
  if ($HasLocal -and $ScriptDir -ne $Dest) { Install-FromLocal } else { git clone $RepoUrl $Dest }
}

Write-Host "✅ pixel-office 技能已安装到：$Dest"
Write-Host "下一步：重启/刷新客户端技能列表，然后在像素办公室控制台点「➕ 接入新 agent」，"
Write-Host "把生成的安装指令粘贴给 agent，或直接对 agent 说「接入办公室」并给出 Hub 地址与一次性 token。"
