# =================
# Stage 1: Builder
# =================
FROM ubuntu:22.04 AS builder

# Install build deps and curl for model download
RUN apt-get update && apt-get install -y \
    git build-essential cmake curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Build llama.cpp (CPU)
RUN git clone --branch b6795 https://github.com/ggml-org/llama.cpp /opt/llama.cpp && \
    cmake -S /opt/llama.cpp -B /opt/llama.cpp/build -DUSE_CUBLAS=OFF -DLLAMA_CURL=OFF -DBUILD_SHARED_LIBS=OFF && \
    cmake --build /opt/llama.cpp/build -j$(nproc)

# Download the model
ARG MODEL_URL
ENV MODEL_URL=$MODEL_URL
RUN mkdir /models && \
    curl -L "$MODEL_URL" --progress-bar -C - -o /models/$(basename "${MODEL_URL%%\?*}")

# =================
# Stage 2: Runtime
# =================
FROM ubuntu:22.04

RUN apt-get update && apt-get install -y libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy server binary and model
COPY --from=builder /opt/llama.cpp/build/bin/llama-server /usr/local/bin/
COPY --from=builder /models /models

WORKDIR /models
ENV PATH=/usr/local/bin:$PATH

ARG MODEL_URL
ENV MODEL_URL=$MODEL_URL

EXPOSE 8080
CMD sh -c "llama-server -m /models/$(basename $MODEL_URL) --host 0.0.0.0 --port 8080 -ngl 0"
