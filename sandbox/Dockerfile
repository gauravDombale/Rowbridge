FROM python:3.14.11-slim-trixie
COPY harness.py /harness.py
USER 65534:65534
ENTRYPOINT ["python", "-I", "-S", "/harness.py"]
