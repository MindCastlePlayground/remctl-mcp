#!/usr/bin/env bash
# remctl-mcp 一键安装脚本 (Linux / macOS)
# 用法: chmod +x setup.sh && ./setup.sh

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

echo -e "${CYAN}============================================${NC}"
echo -e "${CYAN}  remctl-mcp MCP Server Setup${NC}"
echo -e "${CYAN}============================================${NC}"
echo ""

# --- 1. 检查 Python ---
echo -e "${YELLOW}[1/4] 检查 Python 环境...${NC}"
PYTHON=""
for cmd in python3 python; do
    if command -v "$cmd" &>/dev/null; then
        v=$("$cmd" --version 2>&1)
        if [ $? -eq 0 ]; then
            PYTHON="$cmd"
            echo -e "  ${GREEN}[OK] 找到 $v${NC}"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    echo -e "  ${RED}[ERROR] 未找到 Python。请安装 Python 3.10+。${NC}"
    exit 1
fi

# --- 2. 安装 remctl-mcp 包与依赖 (asyncssh, pypsrp) ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo -e "${YELLOW}[2/4] 安装 remctl-mcp (asyncssh, pypsrp)...${NC}"
if "$PYTHON" -m pip install -e "$SCRIPT_DIR" --quiet 2>/dev/null; then
    echo -e "  ${GREEN}[OK] remctl-mcp 已安装${NC}"
else
    echo -e "  ${YELLOW}尝试用户级安装...${NC}"
    "$PYTHON" -m pip install --user -e "$SCRIPT_DIR" --quiet
    echo -e "  ${GREEN}[OK] remctl-mcp 已安装 (user)${NC}"
fi

# --- 3. 创建默认状态目录 ---
STATE_DIR="${REMCTL_MCP_HOME:-$HOME/.remctl_mcp}"
if [ ! -d "$STATE_DIR" ]; then
    mkdir -p "$STATE_DIR"
    echo -e "${GREEN}[3/4] 创建状态目录: $STATE_DIR${NC}"
else
    echo -e "${GREEN}[3/4] 状态目录已存在: $STATE_DIR${NC}"
fi

# --- 4. 生成 MCP 配置文件 (无需 cwd) ---
echo -e "${YELLOW}[4/4] 生成 MCP 配置文件...${NC}"

CLAUDE_CONFIG="$SCRIPT_DIR/.mcp.json"
cat > "$CLAUDE_CONFIG" << EOF
{
  "mcpServers": {
    "remctl": {
      "command": "remctl-mcp"
    }
  }
}
EOF
echo -e "  ${GREEN}[OK] Claude Code 配置: $CLAUDE_CONFIG${NC}"

OPENCODE_CONFIG="$SCRIPT_DIR/opencode.json"
cat > "$OPENCODE_CONFIG" << EOF
{
  "\$schema": "https://opencode.ai/config.json",
  "mcp": {
    "remctl": {
      "type": "local",
      "command": ["remctl-mcp"],
      "enabled": true
    }
  }
}
EOF
echo -e "  ${GREEN}[OK] OpenCode 配置:    $OPENCODE_CONFIG${NC}"

echo ""
echo -e "${CYAN}============================================${NC}"
echo -e "${GREEN}  安装完成！${NC}"
echo -e "${CYAN}============================================${NC}"
echo ""
echo "手动测试: remctl-mcp"
echo "状态目录: $STATE_DIR"
echo ""

echo -e "${YELLOW}验证模块导入...${NC}"
if "$PYTHON" -c "from remctl_mcp.constants import Meta; print(f'  [OK] {Meta.name} v{Meta.version} 可正常导入')" 2>/dev/null; then
    true
else
    echo -e "  ${YELLOW}[WARN] 模块导入失败，请检查 Python PATH${NC}"
fi
