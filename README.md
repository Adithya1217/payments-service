# Payments & Order Service

A FastAPI and PostgreSQL service for order creation, idempotent retries, and payment state transitions. The portfolio demo uses synthetic data to show one order moving from `PENDING` to `AWAITING_PAYMENT` to `PAID`.

[Open the live portfolio demo](https://payments-service-dp3k.onrender.com/). The first visit after a period of inactivity may take about a minute.

## Run the portfolio demo

```sh
docker build -f Dockerfile.demo -t payments-portfolio .
docker run --rm -e PORT=8080 -p 127.0.0.1:8080:8080 payments-portfolio
```

Open [localhost:8080](http://localhost:8080). The UI shows the original and replayed responses, one persisted order, and a simulated capture. The database is rebuilt on startup. The demo uses a local PostgreSQL 15 socket and requires zero credentials. The demo UI and evidence are read-only.

## Deploy to Render

Create one **Free Web Service** from this repository on `main`. Choose **Docker**, leave the root directory and Docker command at their defaults, set the Dockerfile path to `./Dockerfile.demo`, and set the health check path to `/health`. The container uses Render's `PORT`. Leave environment variables and disks empty. [Render Docker guide](https://render.com/docs/docker) · [Free service limits](https://render.com/docs/free)

Open the service URL and check `/health`. Free services sleep after idle time, so the first request can take about a minute. At each boot the service applies Alembic and runs the fixed scenario before accepting requests.

Run the local container check with `bash tests/demo_smoke.sh`. For the separate Compose deployment with Razorpay Test Mode, see the [deployment guide](docs/deploy.md). The [design and work log](SOLUTION.md) describes the service's transaction boundaries and failure recovery.
