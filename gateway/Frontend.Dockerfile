# Resolved to an immutable vendor digest before the NAS installation is used.
ARG FRONTEND_BASE=nginx/nginx-unprivileged@sha256:44e74ca483234093081138b6d7b6f561d55557756a2deefc3a5056148defeb99
FROM ${FRONTEND_BASE}
COPY gateway/nginx.conf /etc/nginx/nginx.conf
EXPOSE 8080
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
