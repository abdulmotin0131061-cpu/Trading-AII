FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY Trading-AII-Guardian/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY Trading-AII-Guardian/guardian ./guardian
CMD ["python", "-m", "guardian.runner"]
