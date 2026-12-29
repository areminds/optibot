# Alpaca Options Scanner CDK (\$0/month Architecture)

A zero-cost, WAF-free serverless options scanner deployed via AWS CDK (Python) to identify covered call and buy-write candidates on sub-\$20 liquid US stocks (`SOFI`, `NU`, `AAL`, `F`, `RIOT`, `SNAP`, `HIMS`).

## Architecture & Cost Protection (\$0.00/mo)
* **AWS Lambda (`Python 3.13`):** Zero-dependency standard-library handler (`urllib.request`, `256 MB` RAM, `15s` timeout) with **Reserved Concurrency capped at `2`** to prevent traffic bursts or API rate-limit overruns.
* **CloudFront + Origin Access Control (OAC):** Exposes an IAM-authenticated Lambda Function URL strictly through CloudFront (`10,000,000` free requests/month + free **AWS Shield Standard** DDoS protection). Direct calls to the raw `.lambda-url` endpoint are rejected by AWS at \$0 cost.
* **Edge Auth CloudFront Function (`JS 2.0`):** Validates `?token=<SCANNER_SECRET>` at AWS edge locations (`2,000,000` free invocations/month), blocking unauthorized requests with `403 Forbidden` before Lambda executes—eliminating the ~\$5–\$6/month cost of AWS WAF.
* **EventBridge Scheduler:** Triggers automatically every weekday at **10:05 AM `America/New_York`** (`cron(5 10 ? * MON-FRI *)`, automatically adjusting for US Daylight Saving Time).
* **Telegram Bot Alerts:** Sends formatted Markdown summaries with net credit (after `~$0.15/contract` IBKR Tiered commissions), **Cycle Return %**, **Annualized Return %**, and **Win Probability (`1 - Delta`)**.

---

## Project Structure

```text
alpaca-scanner-cdk/
├── app.py                  # CDK entrypoint (loads .env.local or .env.prod via -c env=...)
├── scanner_stack.py        # Lambda, Function URL, CloudFront OAC, Edge Auth & Scheduler
├── requirements.txt        # CDK dependencies (aws-cdk-lib, constructs, python-dotenv)
├── cdk.json                # CDK app configuration
├── .env.example            # Committed template of required environment variables
├── .env.local              # Local AWS Emulator credentials & routing (gitignored)
├── .env.prod               # Live AWS account credentials & secrets (gitignored)
├── .gitignore              # Excludes .env*, .venv/, cdk.out/, and build artifacts
└── src/
    └── app.py              # Zero-dependency Python 3.13 Lambda scanner handler
```

---

## Scanner Filter Rules
* **Watchlist:** `SOFI`, `NU`, `AAL`, `F`, `RIOT`, `SNAP`, `HIMS`
* **Contract Type:** Out-of-the-money (OTM) Calls (`strike > spot_price`)
* **Expiration Window:** `5` to `16` DTE
* **Delta Range:** `0.18` to `0.35` (`65%`–`82%` probability of expiring OTM / keeping shares)
* **Liquidity:** Bid/Ask spread `<= $0.05`
* **Metrics Reported:** Net credit after `$0.15/contract` IBKR Tiered commission, Cycle Return %, Annualized Return %, and Win Probability.

---

## Setup & Installation

1. **Create and activate a virtual environment:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Configure environment files:**
   Copy `.env.example` into `.env.local` and `.env.prod` (never commit `.env.local` or `.env.prod`):
   ```bash
   cp .env.example .env.local
   cp .env.example .env.prod
   ```

   **`.env.local` (Local AWS Emulator):**
   ```env
   ALPACA_API_KEY=your_alpaca_paper_key
   ALPACA_SECRET_KEY=your_alpaca_paper_secret
   TELEGRAM_BOT_TOKEN=your_telegram_bot_token
   TELEGRAM_CHAT_ID=your_telegram_chat_id
   SCANNER_SECRET=local_test_secret_123

   AWS_ENDPOINT_URL=https://127.0.0.1:9297
   AWS_CA_BUNDLE=${HOME}/.aws/emulator/9297/ca.pem
   AWS_SHARED_CREDENTIALS_FILE=${HOME}/.aws/emulator/9297/emulator_credentials
   AWS_CONFIG_FILE=${HOME}/.aws/emulator/9297/config
   AWS_REGION=us-east-1
   AWS_DEFAULT_REGION=us-east-1
   CDK_DEFAULT_ACCOUNT=000000000000
   CDK_DEFAULT_REGION=us-east-1
   ```

   **`.env.prod` (Live AWS Account — `us-east-1`):**
   ```env
   ALPACA_API_KEY=your_alpaca_paper_key
   ALPACA_SECRET_KEY=your_alpaca_paper_secret
   TELEGRAM_BOT_TOKEN=your_telegram_bot_token
   TELEGRAM_CHAT_ID=your_telegram_chat_id
   SCANNER_SECRET=replace_with_32_char_hex_secret

   AWS_REGION=us-east-1
   AWS_DEFAULT_REGION=us-east-1
   CDK_DEFAULT_ACCOUNT=123456789012
   CDK_DEFAULT_REGION=us-east-1
   ```
   *(Generate a strong `SCANNER_SECRET` using `openssl rand -hex 16`.)*

---

## Local Testing

### 1. Direct Python Invocation (Fastest — No Docker Required)
Tests live Alpaca market data, filtering, return math, and Telegram formatting directly on your machine:
```bash
set -a && source .env.local && set +a
python3 -c 'import src.app as app; print(app.lambda_handler({}, None))'
```

### 2. Local Virtual AWS Testing with `aws-emulator` & `cdkd`
1. **Start AWS Emulator** (state is in-memory and resets when stopped):
   * **Linux:**
     ```bash
     aws-emulator -p 9297 --telemetry off
     ```
   * **macOS / Windows (Docker):**
     ```bash
     docker run --rm -p 127.0.0.1:9297:9297 -v "$HOME/.aws/emulator:$HOME/.aws/emulator" aws-emulator -p 9297 --telemetry off
     ```

2. **Deploy and invoke locally using `cdkd` (CDK Direct):**
   ```bash
   cdkd deploy --aws-emulator -c env=local
   cdkd local invoke AlpacaOptionsScannerStack/OptionsScannerFunction --from-state --aws-emulator --event '{}'
   ```

3. **Alternative using standard `cdk` CLI against `aws-emulator`:**
   ```bash
   unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE
   set -a && source .env.local && set +a
   cdk bootstrap aws://000000000000/us-east-1 -c env=local
   cdk deploy -c env=local
   ```

---

## Live AWS Deployment (`us-east-1`)

1. **Clear any local emulator variables from your shell and load `.env.prod`:**
   ```bash
   unset AWS_ENDPOINT_URL AWS_CA_BUNDLE AWS_SHARED_CREDENTIALS_FILE AWS_CONFIG_FILE
   set -a && source .env.prod && set +a
   ```

2. **Bootstrap (first time only) and deploy:**
   ```bash
   cdk bootstrap aws://${CDK_DEFAULT_ACCOUNT}/us-east-1 -c env=prod
   cdk deploy -c env=prod
   ```

3. **Manual On-Demand Trigger:**
   After deployment finishes, copy the `ManualTriggerUrl` from the CloudFormation stack outputs (`https://<distribution-id>.cloudfront.net/?token=<SCANNER_SECRET>`) and bookmark it on your phone or browser to run a scan anytime during market hours.
