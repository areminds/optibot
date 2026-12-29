import os

from aws_cdk import (
    CfnOutput,
    Duration,
    Stack,
)
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as _lambda
from aws_cdk import aws_scheduler as scheduler
from constructs import Construct


class AlpacaScannerStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Validate required environment variables before building resources
        required = ["ALPACA_API_KEY", "ALPACA_SECRET_KEY", "SCANNER_SECRET"]
        missing = [
            k for k in required
            if not os.environ.get(k, "").strip()
            or os.environ[k].strip().lower().startswith(("your_", "replace_with_"))
        ]
        if missing:
            raise ValueError(
                f"Missing or placeholder environment variables for CDK deploy: {', '.join(missing)}"
            )
        scanner_secret = os.environ["SCANNER_SECRET"]

        # 1. Explicit Lambda Execution Role (zero circular dependency)
        lambda_role = iam.Role(
            self,
            "OptionsScannerRole",
            assumed_by=iam.ServicePrincipal("lambda." + "amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
            inline_policies={
                "SelfAsyncInvoke": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            actions=["lambda:InvokeFunction"],
                            resources=[
                                f"arn:aws:lambda:{self.region}:{self.account}:function:alpaca-options-scanner"
                            ],
                        )
                    ]
                )
            },
        )

        # 2. Zero-dependency Python 3.13 Lambda Function
        scanner_fn = _lambda.Function(
            self,
            "OptionsScannerFunction",
            function_name="alpaca-options-scanner",
            role=lambda_role,  # type: ignore[arg-type]
            runtime=_lambda.Runtime.PYTHON_3_13,
            handler="app.lambda_handler",
            code=_lambda.Code.from_asset("src"),
            memory_size=256,
            timeout=Duration.seconds(15),
            reserved_concurrent_executions=5,
            environment={
                "ALPACA_API_KEY": os.environ["ALPACA_API_KEY"],
                "ALPACA_SECRET_KEY": os.environ["ALPACA_SECRET_KEY"],
                "TELEGRAM_BOT_TOKEN": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
                "TELEGRAM_CHAT_ID": os.environ.get("TELEGRAM_CHAT_ID", ""),
            },
        )

        fn_url = scanner_fn.add_function_url(
            auth_type=_lambda.FunctionUrlAuthType.AWS_IAM,
        )

        edge_auth_fn = cloudfront.Function(
            self,
            "EdgeAuthFunction",
            function_name="scanner-edge-token-check",
            runtime=cloudfront.FunctionRuntime.JS_2_0,
            code=cloudfront.FunctionCode.from_inline(
                f"""
                function handler(event) {{
                    var qs = event.request.querystring;
                    if (!qs.token || qs.token.value !== '{scanner_secret}') {{
                        return {{
                            statusCode: 403,
                            statusDescription: 'Forbidden',
                            body: 'Forbidden'
                        }};
                    }}
                    return event.request;
                }}
                """
            ),
        )

        distribution = cloudfront.Distribution(
            self,
            "ScannerDistribution",
            http_version=cloudfront.HttpVersion.HTTP2_AND_3,
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.FunctionUrlOrigin.with_origin_access_control(fn_url),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                function_associations=[
                    cloudfront.FunctionAssociation(
                        function=edge_auth_fn,
                        event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                    )
                ],
            ),
        )

        scheduler_role = iam.Role(
            self,
            "SchedulerInvokeRole",
            assumed_by=iam.ServicePrincipal("scheduler." + "amazonaws.com"),
        )

        # Allow async self-invocation for non-blocking Telegram delivery
        scanner_fn.grant_invoke(scheduler_role)

        scheduler.CfnSchedule(
            self,
            "MarketOpenScanSchedule",
            name="alpaca-scanner-1005-et",
            schedule_expression="cron(5 10 ? * MON-FRI *)",
            schedule_expression_timezone="America/New_York",
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(
                mode="OFF"
            ),
            target=scheduler.CfnSchedule.TargetProperty(
                arn=scanner_fn.function_arn,
                role_arn=scheduler_role.role_arn,
            ),
        )

        CfnOutput(
            self,
            "ManualTriggerUrl",
            description="Bookmark this URL on your phone to trigger an on-demand scan",
            value=f"https://{distribution.distribution_domain_name}/?token={scanner_secret}",
        )
