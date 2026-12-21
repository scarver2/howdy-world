# _infrastructure/proxy/nginx/Dockerfile
FROM nginx:1.31.11-alpine

# Remove default config
RUN rm -rf /etc/nginx/nginx.conf /etc/nginx/conf.d/*

# Copy Howdy World full configuration
COPY nginx.conf /etc/nginx/nginx.conf

# Copy Howdy World endpoint configuration
COPY conf.d/ /etc/nginx/conf.d/

EXPOSE 80

# nosemgrep: missing-user -- the nginx master needs root only to bind port 80; nginx.conf sets `user nginx;` so workers drop to the image's nginx user
CMD ["nginx", "-g", "daemon off;"]