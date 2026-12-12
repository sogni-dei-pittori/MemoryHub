#!/bin/sh
# 容器启动前生成 config.yaml：把环境变量落到应用真正读取的配置里。
# 这样镜像本身不含任何本机路径，也不需要在代码里加环境变量分支。
set -eu

: "${MH_DATA_DIR:=/app/data}"
: "${MH_NOTES_DIR:=${MH_DATA_DIR}/notes}"
: "${MH_DB_PATH:=${MH_DATA_DIR}/memory.db}"
: "${MH_HOST:=0.0.0.0}"
: "${MH_PORT:=8765}"
: "${MH_ALLOWED_HOSTS:=127.0.0.1,localhost}"

mkdir -p "$MH_NOTES_DIR" "${MH_DATA_DIR}/backups"

# 反向代理会用域名当 Host，漏配就会 400；这里自动把域名加进白名单
if [ -n "${MH_DOMAIN:-}" ]; then
  case ",${MH_ALLOWED_HOSTS}," in
    *",${MH_DOMAIN},"*) ;;
    *) MH_ALLOWED_HOSTS="${MH_ALLOWED_HOSTS},${MH_DOMAIN}" ;;
  esac
fi

# 逗号分隔 -> YAML 列表
HOSTS_YAML=$(printf '%s' "$MH_ALLOWED_HOSTS" | awk -F',' '{
  for (i = 1; i <= NF; i++) {
    gsub(/^[ \t]+|[ \t]+$/, "", $i)
    if ($i != "") printf "    - %s\n", $i
  }
}')

{
  echo "server:"
  echo "  host: ${MH_HOST}"
  echo "  port: ${MH_PORT}"
  echo "  allowed_hosts:"
  printf '%s' "$HOSTS_YAML"
  if [ -n "${MH_PUBLIC_ORIGIN:-}" ]; then
    echo "  public_origin: \"${MH_PUBLIC_ORIGIN}\""
  fi
  echo ""
  echo "storage:"
  echo "  notes_dir: \"${MH_NOTES_DIR}\""
  echo "  db_path: \"${MH_DB_PATH}\""
} > /app/config.yaml

echo "[deploy] host=${MH_HOST} port=${MH_PORT} notes=${MH_NOTES_DIR}"
echo "[deploy] allowed_hosts=${MH_ALLOWED_HOSTS}"

exec "$@"
