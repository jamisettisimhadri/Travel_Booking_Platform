# Tripway — Windows Dev & Linux Production Deployment

## Windows development (existing env)

```powershell
cd C:\360prt\traveling_booking_platform\code\travel_booking
C:\360prt\traveling_booking_platform\code\travel\Scripts\python.exe manage.py migrate
C:\360prt\traveling_booking_platform\code\travel\Scripts\python.exe manage.py runserver 127.0.0.1:8000 --noreload
```

- Without Redis: cache falls back to LocMem, Celery runs eager (tasks inline). Works end-to-end (booking → payment → email + PDF).
- With Redis (optional): install `redis-server` (WSL/Docker), set in `.env`:
  ```
  REDIS_URL=redis://127.0.0.1:6379/0
  CELERY_BROKER_URL=redis://127.0.0.1:6379/0
  CELERY_TASK_ALWAYS_EAGER=false
  ```
  Then in two extra terminals:
  ```powershell
  celery -A travel_booking worker --loglevel=INFO
  celery -A travel_booking beat --loglevel=INFO
  ```

## Linux production (Nginx + Gunicorn + MySQL + Redis + Celery)

### Option A — Docker Compose (fastest)
```bash
cd /var/www/tripway/travel_booking
cp .env.example .env.production   # fill secrets, set DEBUG=false, HTTPS, DB, email
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml exec web python manage.py migrate
# Put `deploy/nginx/tripway.conf` in /etc/nginx/sites-available/tripway, certbot for HTTPS
```

### Option B — Bare metal (systemd + Gunicorn)
1. Create venv, `pip install -r requirements.txt`, set `.env.production`, `collectstatic`.
2. Install MySQL tuning: merge `deploy/mysql/my.cnf` into server config; restart MySQL.
3. Start Redis (`redis-server --appendonly yes`).
4. Install systemd units:
   ```bash
   sudo cp deploy/systemd/tripway-celery.service /etc/systemd/system/
   sudo cp deploy/systemd/tripway-celery-beat.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tripway-celery tripway-celery-beat
   sudo systemctl enable --now tripway-gunicorn  # create from gunicorn conf if needed
   ```
5. Nginx: `sudo cp deploy/nginx/tripway.conf /etc/nginx/sites-available/tripway && sudo ln -s … && sudo nginx -t && sudo systemctl reload nginx`
6. HTTPS: `sudo certbot --nginx -d tripway.example -d www.tripway.example`

### Health & monitoring
- `GET /api/health/` (DB/cache/Celery + CPU/RAM when `psutil` is installed)
- `GET /api/metrics/` (users/bookings/emails)
- Logs: gunicorn + Celery systemd logs; Django `LOGGING` to console; slow API warnings when `> SLOW_QUERY_MS`.

### Backups
- Windows: `.\deploy\backup-db.ps1 -OutDir "C:\backups"`
- Linux: `mysqldump -h localhost -P 3306 -u tripway -p travel_booking | gzip > /var/backups/tripway_$(date +%F_%H%M).sql.gz`
  Schedule via cron/systemd timer. Test restores quarterly.

### Load testing (do not claim capacity without results)
```bash
locust -f locustfile.py --host https://tripway.example --users 50 --spawn-rate 5 --run-time 5m --headless -L WARNING
# Then 100, 250, 500, 1000 by editing --users. Collect avg/p95/p99/RPS/error%.
```
