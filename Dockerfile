# JAY Trivia Addon. Author: SugaredHat15159.
FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt>=2.0.0
COPY run_trivia.py .
CMD ["python", "run_trivia.py"]
