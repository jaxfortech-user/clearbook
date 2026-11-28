#!/bin/bash
set -e

DOMAIN=$1
DUCKDNS_TOKEN=$2

if [ -z "$DOMAIN" ] || [ -z "$DUCKDNS_TOKEN" ]; then
  echo "Usage: ./setup_ec2.sh <subdomain> <duckdns_token>"
  echo "Example: ./setup_ec2.sh clearbook-app 34702e69-d83e-4e2e-a645-d2e007bab141"
  exit 1
fi

FULL_DOMAIN="${DOMAIN}.duckdns.org"

echo "==> Setting up Clearbook server for $FULL_DOMAIN"

# Update system
echo "==> Updating system packages..."
sudo apt-get update -y
sudo apt-get upgrade -y

# Install Docker
echo "==> Installing Docker..."
sudo apt-get install -y ca-certificates curl gnupg lsb-release
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(lsb_release -cs) stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update -y
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin

# Add ubuntu user to docker group
sudo usermod -aG docker ubuntu

# Install Docker Compose standalone
echo "==> Installing Docker Compose..."
sudo curl -L "https://github.com/docker/compose/releases/download/v2.24.0/docker-compose-linux-x86_64" -o /usr/local/bin/docker-compose
sudo chmod +x /usr/local/bin/docker-compose

# Install Nginx
echo "==> Installing Nginx..."
sudo apt-get install -y nginx

# Install Certbot
echo "==> Installing Certbot..."
sudo apt-get install -y certbot python3-certbot-nginx

# Install Git
echo "==> Installing Git..."
sudo apt-get install -y git

# Setup DuckDNS renewal cron
echo "==> Setting up DuckDNS auto-renewal..."
mkdir -p ~/duckdns
cat > ~/duckdns/duck.sh << EOF
#!/bin/bash
echo url="https://www.duckdns.org/update?domains=${DOMAIN}&token=${DUCKDNS_TOKEN}&ip=" | curl -k -o ~/duckdns/duck.log -K -
EOF
chmod +x ~/duckdns/duck.sh
(crontab -l 2>/dev/null; echo "*/5 * * * * ~/duckdns/duck.sh >/dev/null 2>&1") | crontab -

# Configure Nginx for the backend API (initially HTTP only, then we'll add SSL)
echo "==> Configuring Nginx..."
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
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_read_timeout 86400;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/clearbook /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx
sudo systemctl enable nginx

# Get SSL certificate from Let's Encrypt
echo "==> Getting SSL certificate..."
sudo certbot --nginx -d ${FULL_DOMAIN} --non-interactive --agree-tos --email admin@${FULL_DOMAIN} --redirect || echo "WARNING: SSL cert failed - run manually later"

# Create app directory
echo "==> Creating app directories..."
mkdir -p ~/clearbook
mkdir -p ~/clearbook/logs

# Create systemd service for the backend
echo "==> Creating systemd service..."
sudo tee /etc/systemd/system/clearbook.service << EOF
[Unit]
Description=Clearbook Backend
After=network.target docker.service
Requires=docker.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/clearbook
ExecStart=/usr/local/bin/docker-compose -f docker-compose.prod.yml up
ExecStop=/usr/local/bin/docker-compose -f docker-compose.prod.yml down
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable clearbook

# Setup log rotation
sudo tee /etc/logrotate.d/clearbook << EOF
/home/ubuntu/clearbook/logs/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
}
EOF

echo ""
echo "========================================"
echo "  Server setup complete!"
echo "========================================"
echo ""
echo "  Domain:  https://${FULL_DOMAIN}"
echo "  App dir: ~/clearbook"
echo ""
echo "  Next steps:"
echo "  1. Clone your repo: git clone https://github.com/jaxfortech-user/clearbook.git ~/clearbook"
echo "  2. Create .env file: cp ~/clearbook/backend/.env.example ~/clearbook/backend/.env"
echo "  3. Edit .env with your secrets"
echo "  4. Start: sudo systemctl start clearbook"
echo ""
echo "========================================"