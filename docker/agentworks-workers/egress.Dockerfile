# The egress gate for AgentWorks worker networks (#335). Standard library only.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY scripts/agentworks_egress_proxy.py /usr/local/libexec/agentworks_egress_proxy.py
USER 65534:65534
ENTRYPOINT ["python3", "-u", "/usr/local/libexec/agentworks_egress_proxy.py"]
