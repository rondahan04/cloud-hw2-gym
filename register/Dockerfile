# Image for the register service: registers users and validates their API keys.
# Built and started by docker-compose.yml (build: ./register), not by hand.

# Base image: official Python 3.12 on a small Debian (same as assignment 1)
FROM python:3.12-slim

# Working directory inside the container; the commands below run here
WORKDIR /app

# Install the libraries first. This layer is cached and only rebuilt when
# requirements.txt changes, not every time app.py changes (lecture 3B).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The application itself
COPY app.py .

# Documentation: the container port the service listens on. Other containers
# reach it as http://register:8000 on the Docker network.
EXPOSE 8000

# One process only: /kill/register runs os._exit(1), which must end the
# container's main process so Docker sees the crash and restarts it.
CMD ["python3", "app.py"]
