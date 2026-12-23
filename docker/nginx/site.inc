# The dashboard. Every page address is answered with index.html; the page does the rest.
root /usr/share/nginx/html;
server_tokens off;
include headers.inc;

location / {
  try_files $uri /index.html;
  add_header Cache-Control no-cache always;
  include headers.inc;
}
location /assets/ { # file names contain a hash of their content
  try_files $uri =404;
  add_header Cache-Control "public, max-age=31536000, immutable";
  include headers.inc;
}
