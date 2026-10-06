# 多阶段构建：rust 镜像编译 → slim 运行时（SPEC §6）
FROM rust:1.95-bookworm AS builder
WORKDIR /app
COPY Cargo.toml Cargo.lock* ./
COPY src ./src
RUN cargo build --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=builder /app/target/release/multi_run_logs_server /usr/local/bin/server
ENV DB_PATH=/data/app.db
RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8080
CMD ["server"]
