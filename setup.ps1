# remctl-mcp 一键安装脚本 (Windows PowerShell)
# 用法: .\setup.ps1

$ErrorActionPreference = "Stop"

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  remctl-mcp MCP Server Setup" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""

# --- 1. 检查 Python ---
Write-Host "[1/4] 检查 Python 环境..." -ForegroundColor Yellow
$python = $null
foreach ($cmd in @("python3", "python")) {
    try {
        $v = & $cmd --version 2>&1
        if ($LASTEXITCODE -eq 0) {
            $python = $cmd
            Write-Host "  [OK] 找到 $v" -ForegroundColor Green
            break
        }
    } catch {}
}

if (-not $python) {
    Write-Host "  [ERROR] 未找到 Python。请安装 Python 3.10+ 并加入 PATH。" -ForegroundColor Red
    exit 1
}

# --- 2. 安装 remctl-mcp 包与依赖 (asyncssh, pypsrp) ---
Write-Host "[2/4] 安装 remctl-mcp (asyncssh, pypsrp)..." -ForegroundColor Yellow
& $python -m pip install -e $PSScriptRoot --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host "  [ERROR] 安装失败。" -ForegroundColor Red
    exit 1
}
Write-Host "  [OK] remctl-mcp 已安装" -ForegroundColor Green

# --- 3. 创建默认状态目录 ---
$stateDir = if ($env:REMCTL_MCP_HOME) { $env:REMCTL_MCP_HOME } else { Join-Path $HOME ".remctl_mcp" }
if (-not (Test-Path $stateDir)) {
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
    Write-Host "[3/4] 创建状态目录: $stateDir" -ForegroundColor Green
} else {
    Write-Host "[3/4] 状态目录已存在: $stateDir" -ForegroundColor Green
}

# --- 4. 生成 MCP 配置文件 (无需 cwd) ---
Write-Host "[4/4] 生成 MCP 配置文件..." -ForegroundColor Yellow

$claudeConfig = @{
    mcpServers = @{
        "remctl" = @{
            command = "remctl-mcp"
        }
    }
}
$claudeConfigPath = Join-Path $PSScriptRoot ".mcp.json"
$claudeConfig | ConvertTo-Json -Depth 4 | Set-Content -Path $claudeConfigPath -Encoding UTF8
Write-Host "  [OK] Claude Code 配置: $claudeConfigPath" -ForegroundColor Green

$opencodeConfig = @{
    '$schema' = "https://opencode.ai/config.json"
    mcp = @{
        "remctl" = @{
            type    = "local"
            command = @("remctl-mcp")
            enabled = $true
        }
    }
}
$opencodeConfigPath = Join-Path $PSScriptRoot "opencode.json"
$opencodeConfig | ConvertTo-Json -Depth 4 | Set-Content -Path $opencodeConfigPath -Encoding UTF8
Write-Host "  [OK] OpenCode 配置:    $opencodeConfigPath" -ForegroundColor Green

Write-Host ""
Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  安装完成！" -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "手动测试: remctl-mcp"
Write-Host "状态目录: $stateDir"
Write-Host ""

Write-Host "验证模块导入..." -ForegroundColor Yellow
try {
    & $python -c "from remctl_mcp.constants import Meta; print(f'  [OK] {Meta.name} v{Meta.version} 可正常导入')"
} catch {
    Write-Host "  [WARN] 模块导入失败: $_" -ForegroundColor Yellow
}
