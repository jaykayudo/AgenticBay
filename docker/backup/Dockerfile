# pg_dump/pg_restore plus rclone for docker-compose.prod.yml's backup service.
# The Postgres major version must match the server's (pgvector/pgvector:pg17).
FROM postgres:17-alpine
RUN apk add --no-cache rclone
COPY backup.sh /usr/local/bin/backup.sh
ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["loop"]
