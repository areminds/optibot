import os
import sys
from pathlib import Path
from dotenv import load_dotenv
import aws_cdk as cdk
from scanner_stack import AlpacaScannerStack

app = cdk.App()

# Read '-c env=local' or '-c env=prod' (defaults to 'local' to prevent accidental prod deploys)
target_env = app.node.try_get_context("env") or "local"
env_file = Path(__file__).parent / f".env.{target_env}"

if not env_file.exists():
    sys.exit(f"Error: Missing environment file {env_file}. Create it before running CDK.")

# Load variables and expand ${HOME} if present in paths like AWS_CA_BUNDLE
load_dotenv(dotenv_path=env_file, override=True)
for key in ("AWS_CA_BUNDLE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE"):
    if os.environ.get(key):
        os.environ[key] = os.path.expandvars(os.environ[key])

# Clear emulator overrides when deploying to prod
if target_env == "prod":
    for key in ("AWS_ENDPOINT_URL", "AWS_CA_BUNDLE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE"):
        os.environ.pop(key, None)

AlpacaScannerStack(
    app,
    "AlpacaOptionsScannerStack",
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=os.environ.get("CDK_DEFAULT_REGION", "us-east-1"),
    ),
)
app.synth()
