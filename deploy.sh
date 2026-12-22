#!/usr/bin/env bash
# 一台全新的 VPS（Ubuntu/Debian，有公网 IP、域名已解析过来）上跑这一条就部署完：
#     bash deploy.sh phone.example.com
# 脚本会自动装 Docker、生成 token、申请 HTTPS 证书，最后打印两个地址。
set -euo pipefail

DOMAIN_ARG="${1:-}"
if [ -z "$DOMAIN_ARG" ]; then
  echo "用法: bash deploy.sh 你的域名（要已经解析到这台机器的公网 IP）"
  exit 1
fi

if [ "$(id -u)" != "0" ]; then
  echo "请用 root 跑：sudo bash deploy.sh $DOMAIN_ARG"
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "==> 安装 Docker"
  curl -fsSL https://get.docker.com | sh
fi

cd "$(dirname "$0")"

if [ ! -f .env ]; then
  TOKEN=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
  cat > .env <<EOF
DOMAIN=$DOMAIN_ARG
BRIDGE_TOKEN=$TOKEN
EOF
  echo "==> 已生成 .env（token=$TOKEN）"
else
  set -a; . ./.env; set +a
fi

echo "==> 构建并启动"
docker compose up -d --build

echo "==> 等证书（最多 90 秒）"
for i in $(seq 1 30); do
  if curl -fsS "https://$DOMAIN_ARG/health" >/dev/null 2>&1; then
    break
  fi
  sleep 3
done

set -a; . ./.env; set +a
echo
echo "======================================================"
echo " 豆包 MCP 地址 : https://$DOMAIN_ARG/mcp"
echo " 手机端地址    : https://$DOMAIN_ARG"
echo " 手机端 token  : $BRIDGE_TOKEN"
echo " 自检          : curl https://$DOMAIN_ARG/health"
echo "======================================================"
echo
echo "下一步：把上面两行填进手机的 Termux："
echo "  python phone_agent.py --server https://$DOMAIN_ARG --token $BRIDGE_TOKEN"
