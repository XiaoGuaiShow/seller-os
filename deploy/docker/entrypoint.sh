#!/bin/bash
set -e

echo "====================================="
echo "  SellerOS - starting"
echo "====================================="

mkdir -p /app/data

export SELLER_OS_DATA_DIR=/app/data
export SELLER_OS_HOST=0.0.0.0
export SELLER_OS_PORT=8001
export PYTHONPATH=/app/server
export PYTHONUNBUFFERED=1

# Legacy values must be read before generating fresh credentials.
export SELLER_OS_PASSWORD_HASH="${SELLER_OS_PASSWORD_HASH-${IVYEA_OPS_PASSWORD_HASH-}}"
export SELLER_OS_SECRET="${SELLER_OS_SECRET-${IVYEA_OPS_SECRET-}}"

# Generate password hash from ADMIN_PASSWORD env var
if [ -n "$ADMIN_PASSWORD" ] && [ -z "$SELLER_OS_PASSWORD_HASH" ]; then
    export SELLER_OS_PASSWORD_HASH=$(python3 -c "import bcrypt,sys; print(bcrypt.hashpw(sys.argv[1].encode(), bcrypt.gensalt()).decode())" "$ADMIN_PASSWORD")
fi

# Generate secret if not set
if [ -z "$SELLER_OS_SECRET" ]; then
    export SELLER_OS_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
fi

echo "  Starting backend..."
cd /app/server
python3 -m uvicorn app.main:app \
    --host 0.0.0.0 --port 8001 \
    --log-level info --no-access-log &
BACKEND_PID=$!

for i in $(seq 1 30); do
    if curl -sf http://127.0.0.1:8001/api/health > /dev/null 2>&1; then
        echo "  Backend ready"
        break
    fi
    sleep 1
done

echo "  Starting nginx..."
nginx -g 'daemon off;' &
NGINX_PID=$!

echo ""
echo "====================================="
echo "  Ready! http://localhost:8080"
echo "====================================="

cleanup() {
    kill $NGINX_PID $BACKEND_PID 2>/dev/null || true
    wait
    exit 0
}
trap cleanup SIGTERM SIGINT

wait -n $BACKEND_PID $NGINX_PID
exit $?
