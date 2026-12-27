from app.main import create_app

app = create_app(
    include_gateway=False,
    include_agent=False,
    include_test_hooks=False,
    include_job_api=False,
)
