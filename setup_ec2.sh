#!/bin/bash
set -e

DOMAIN=$1
DUCKDNS_TOKEN=$2

if [ -z "$DOMAIN" ] || [ -z "$DUCKDNS_TOKEN" ]; then
  echo "Usage: ./setup_ec2.sh <subdomain> <duckdns_token>"
  exit 1
fi

FULL_DOMAIN="${DOMAIN}.duckdns.org"
echo "==> Setting up Clearbook server for $FULL_DOMAIN"

sudo apt-get update -y && sudo apt-get upgrade -y

# Docker
sudo apt-get install -y ca-certificates curl gnupg lsb-release
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update -y
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker ubuntu

# Docker Compose
sudo curl -L "https://github.com/docker/compose/releases/download/v2.24.0/docker-compose-linux-x86_64" -o /usr/local/bin/docker-compose
sudo chmod +x /usr/local/bin/docker-compose

# Nginx + Certbot + Git
sudo apt-get install -y nginx certbot python3-certbot-nginx git

# DuckDNS cron
mkdir -p ~/duckdns
echo "#!/bin/bash
echo url=\"https://www.duckdns.org/update?domains=${DOMAIN}&token=${DUCKDNS_TOKEN}&ip=\" | curl -k -o ~/duckdns/duck.log -K -" > ~/duckdns/duck.sh
chmod +x ~/duckdns/duck.sh
(crontab -l 2>/dev/null; echo "*/5 * * * * ~/duckdns/duck.sh >/dev/null 2>&1") | crontab -

# Nginx config
sudo tee /etc/nginx/sites-available/clearbook << EOF
server {
    listen 80;
    server_name ${FULL_DOMAIN};
    location / {
        proxy_pass http://localhost:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
    location /ws/ {
        proxy_pass http://localhost:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host \$host;
        proxy_read_timeout 86400;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/clearbook /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl restart nginx && sudo systemctl enable nginx

# SSL
sudo certbot --nginx -d ${FULL_DOMAIN} --non-interactive --agree-tos --email madhu@clearbook-app.duckdns.org --redirect || echo "WARNING: SSL cert failed"

mkdir -p ~/clearbook/logs
echo "==> Setup complete! Domain: https://${FULL_DOMAIN}"
echo "==> Next: git clone https://github.com/jaxfortech-user/clearbook.git ~/clearbook"
