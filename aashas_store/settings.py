import os
from pathlib import Path
import tempfile
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

# Load local environment variables from .env if present
env_path = BASE_DIR / '.env'
if env_path.exists():
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

# Security Settings
SECRET_KEY = os.environ.get(
    'SECRET_KEY', 
    'django-insecure-aashas-store-secret-key-change-in-prod'
)

# Detect if running in production (Render, Vercel, Railway, or DATABASE_URL provided)
IS_RENDER = 'RENDER' in os.environ or 'RENDER_EXTERNAL_HOSTNAME' in os.environ
IS_VERCEL = 'VERCEL' in os.environ
IS_PRODUCTION = IS_RENDER or IS_VERCEL or os.environ.get('ENV') == 'production' or bool(os.environ.get('DATABASE_URL'))

# Default DEBUG to False in production
if IS_PRODUCTION:
    DEBUG = os.environ.get('DEBUG', 'False').lower() in ('true', '1', 't')
else:
    DEBUG = os.environ.get('DEBUG', 'True').lower() in ('true', '1', 't')

ALLOWED_HOSTS = ['*']

# Reverse proxy & SSL configuration (Crucial for Render & custom domains)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True

# Production SSL Enforcement, Secure Cookies & HSTS Protection
if not DEBUG or IS_PRODUCTION:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year HSTS policy
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True

# CSRF Trusted Origins for Render, custom domains, and Hostinger domain
CSRF_TRUSTED_ORIGINS = [
    'https://*.onrender.com',
    'https://*.railway.app',
    'https://*.vercel.app',
    'https://ashasstore.in',
    'https://www.ashasstore.in',
]
CSRF_EXTRA = os.environ.get('CSRF_TRUSTED_ORIGINS', '')
if CSRF_EXTRA:
    CSRF_TRUSTED_ORIGINS.extend([origin.strip() for origin in CSRF_EXTRA.split(',') if origin.strip()])


# Application Definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'whitenoise.runserver_nostatic',  # Helps runserver serve static with WhiteNoise
    'django.contrib.staticfiles',
    'store.apps.StoreConfig',
]

# Cloudinary Storage Configuration
CLOUDINARY_CLOUD_NAME = os.environ.get('CLOUDINARY_CLOUD_NAME', 'owtliihd')
CLOUDINARY_API_KEY = os.environ.get('CLOUDINARY_API_KEY', '634465815929627')
CLOUDINARY_API_SECRET = os.environ.get('CLOUDINARY_API_SECRET', 'MfP1G3e-dncWMBeKwoSoIx7IGfk')

if CLOUDINARY_CLOUD_NAME:
    if 'cloudinary_storage' not in INSTALLED_APPS:
        INSTALLED_APPS += [
            'cloudinary_storage',
            'cloudinary',
        ]
    CLOUDINARY_STORAGE = {
        'CLOUD_NAME': CLOUDINARY_CLOUD_NAME,
        'API_KEY': CLOUDINARY_API_KEY,
        'API_SECRET': CLOUDINARY_API_SECRET,
    }
    try:
        import cloudinary
        cloudinary.config(
            cloud_name=CLOUDINARY_CLOUD_NAME,
            api_key=CLOUDINARY_API_KEY,
            api_secret=CLOUDINARY_API_SECRET,
            secure=True
        )
    except Exception:
        pass

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',  # WhiteNoise for static files
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'store.middleware.SessionSecurityMiddleware',
]

ROOT_URLCONF = 'aashas_store.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [os.path.join(BASE_DIR, 'templates')],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'store.views.cart_context_processor',
            ],
        },
    },
]

WSGI_APPLICATION = 'aashas_store.wsgi.application'

# Persistent Storage directory (Vercel /tmp, Render Persistent Disk, or local fallback)
PERSISTENT_DATA_DIR = os.environ.get('RENDER_DISK_PATH') or os.environ.get('DATA_DIR')
if IS_VERCEL:
    temp_dir = Path(tempfile.gettempdir())
    temp_dir.mkdir(parents=True, exist_ok=True)
    db_file = temp_dir / 'db.sqlite3'
    if not db_file.exists() and (BASE_DIR / 'db.sqlite3').exists():
        try:
            import shutil
            shutil.copy2(BASE_DIR / 'db.sqlite3', db_file)
        except Exception:
            pass
    media_dir = str(temp_dir / 'media')
    os.makedirs(media_dir, exist_ok=True)
elif PERSISTENT_DATA_DIR and os.path.exists(PERSISTENT_DATA_DIR):
    db_file = Path(PERSISTENT_DATA_DIR) / 'db.sqlite3'
    if not db_file.exists() and (BASE_DIR / 'db.sqlite3').exists():
        try:
            import shutil
            shutil.copy2(BASE_DIR / 'db.sqlite3', db_file)
        except Exception:
            pass
    media_dir = os.path.join(PERSISTENT_DATA_DIR, 'media')
else:
    db_file = BASE_DIR / 'db.sqlite3'
    media_dir = os.path.join(BASE_DIR, 'media')

# Database: PostgreSQL via DATABASE_URL (Render Postgres, Neon, Supabase) with SQLite fallback
DATABASE_URL = os.environ.get('DATABASE_URL')
db_usable = False
if DATABASE_URL:
    try:
        import psycopg2
        # Verify connection availability with short timeout to catch quota exceeded, server unreachable, or bad credentials
        test_conn = psycopg2.connect(DATABASE_URL, connect_timeout=3)
        test_conn.close()
        db_usable = True
    except Exception as exc:
        import logging
        logging.getLogger('django').warning(
            f"Configured DATABASE_URL is unavailable or quota exceeded ({exc}). Automatically falling back to SQLite storage."
        )
        db_usable = False

if db_usable:
    DATABASES = {
        'default': dj_database_url.config(
            default=DATABASE_URL,
            conn_max_age=600,
            conn_health_checks=True,
            ssl_require=not DEBUG,
        )
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': db_file,
            'OPTIONS': {
                'timeout': 30,
            },
        }
    }

# Password Validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

# Static Files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATICFILES_DIRS = [os.path.join(BASE_DIR, 'store', 'static')]
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
WHITENOISE_MANIFEST_STRICT = False
WHITENOISE_MAX_AGE = 31536000  # 1 year browser cache
STORAGES = {
    "default": {
        "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage" if CLOUDINARY_CLOUD_NAME else "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

# Media Files (Uploaded images)
MEDIA_URL = '/media/'
MEDIA_ROOT = media_dir

# Session & Cookie Security Settings - Strict Expiration and Protection
SESSION_COOKIE_AGE = 60 * 60 * 24  # 1 day maximum session duration
SESSION_SAVE_EVERY_REQUEST = False  # Avoid redundant DB session writes on GET requests
SESSION_EXPIRE_AT_BROWSER_CLOSE = True  # Terminate session automatically when browser is closed
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_HTTPONLY = False  # Allows frontend JavaScript to read csrftoken for AJAX
CSRF_USE_SESSIONS = False

# Idle Inactivity Timeouts (in seconds)
SESSION_IDLE_TIMEOUT_STAFF = 1800  # 30 minutes idle timeout for staff / admin
SESSION_IDLE_TIMEOUT_CUSTOMER = 7200  # 2 hours idle timeout for regular members

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Authentication Redirections
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'

# Razorpay Live Credentials (enforce active live keys for real bank settlement)
_env_key_id = (os.environ.get('RAZORPAY_KEY_ID') or '').strip()
RAZORPAY_KEY_ID = 'rzp_live_Tck3w9pvGwRGOY' if (not _env_key_id or _env_key_id.startswith('rzp_test_')) else _env_key_id

_env_key_secret = (os.environ.get('RAZORPAY_KEY_SECRET') or '').strip()
RAZORPAY_KEY_SECRET = 'uct85ngbFuvyRgdqhGYDFdG4' if (not _env_key_secret or 'YourTestKey' in _env_key_secret) else _env_key_secret

# Razorpay Webhook Secret (optional, used to verify webhook signatures)
RAZORPAY_WEBHOOK_SECRET = (os.environ.get('RAZORPAY_WEBHOOK_SECRET') or '').strip()

# Instamojo Credentials & Webhook Salt (Supports both Live and Test/Sandbox modes)
INSTAMOJO_API_KEY = (os.environ.get('INSTAMOJO_API_KEY') or '').strip()
INSTAMOJO_AUTH_TOKEN = (os.environ.get('INSTAMOJO_AUTH_TOKEN') or '').strip()
INSTAMOJO_PRIVATE_SALT = (os.environ.get('INSTAMOJO_PRIVATE_SALT') or '').strip()
INSTAMOJO_MODE = (os.environ.get('INSTAMOJO_MODE') or 'live').strip().lower()
INSTAMOJO_ENDPOINT = 'https://test.instamojo.com/api/1.1/' if INSTAMOJO_MODE == 'test' else 'https://www.instamojo.com/api/1.1/'
# EkQR / UPIGateway API Credentials (Dynamic UPI QR + Real-Time Automated Webhook)
EKQR_API_KEY = (os.environ.get('EKQR_API_KEY') or '47a78188-7070-407d-9b95-70f1de3aad7d').strip()
EKQR_ENDPOINT = (os.environ.get('EKQR_ENDPOINT') or 'https://api.ekqr.in/api/create_order').strip()
# Direct UPI Settings (0% MDR, Direct Google Pay / PhonePe / Paytm / BHIM)
UPI_VPA = (os.environ.get('UPI_VPA') or 'vishnuvinod3737-2@okaxis').strip()
UPI_PAYEE_NAME = (os.environ.get('UPI_PAYEE_NAME') or 'ASHAS STORE').strip()
STORE_WHATSAPP_NUMBER = (os.environ.get('STORE_WHATSAPP_NUMBER') or '918281451481').strip()
ACTIVE_PAYMENT_GATEWAY = (os.environ.get('ACTIVE_PAYMENT_GATEWAY') or 'ekqr').strip().lower()

# Hostinger / Custom SMTP Email Configuration
_email_user = os.environ.get('EMAIL_HOST_USER', '').strip()
if _email_user:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.hostinger.com')
    EMAIL_PORT = int(os.environ.get('EMAIL_PORT', 465))
    EMAIL_USE_SSL = os.environ.get('EMAIL_USE_SSL', 'True').lower() in ('true', '1', 't')
    EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'False').lower() in ('true', '1', 't')
    EMAIL_HOST_USER = _email_user
    EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
    DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', _email_user)
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
    DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'noreply@ashasstore.in')