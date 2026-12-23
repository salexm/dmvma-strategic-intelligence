# The rest of the content security policy is inside the page itself (frontend/vite.config.ts).
add_header Content-Security-Policy "frame-ancestors 'none'" always;
add_header X-Content-Type-Options nosniff always;
add_header X-Frame-Options DENY always;
add_header Referrer-Policy no-referrer always;
add_header Permissions-Policy "camera=(), geolocation=(), microphone=()" always;
