FROM python:3.12-slim
RUN pip install --no-cache-dir boto3==1.34.46
COPY integration.py railway_check.py /check/
CMD ["python3", "-u", "/check/railway_check.py"]
