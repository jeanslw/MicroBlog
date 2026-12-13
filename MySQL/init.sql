-- ============================================================
-- Flask Blog System MySQL Schema
-- Compatible with MySQL 5.7+ / 8.0+; validated under STRICT_TRANS_TABLES
--
-- Usage:
--   mysql -uroot -p microblog < MySQL/init.sql
--   or let the Docker container run it automatically on first start
--   (mounted at /docker-entrypoint-initdb.d/)
--
-- This script is idempotent: CREATE TABLE IF NOT EXISTS for tables,
-- INSERT IGNORE for seed data.
-- The schema matches app/models.py; columns/indexes missing on existing
-- databases are added by idempotent startup migrations in the app.
--
-- Note: this script does NOT create an initial admin account (avoid storing
-- a plaintext password). Create one after startup via docker exec or the
-- web installer; see section 4.7.5 of the README.
-- ============================================================

/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET NAMES utf8mb4 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;

-- SQL_MODE is not forced; the server default is used (STRICT_TRANS_TABLES is
-- recommended in production). To enable strict mode explicitly, uncomment:
-- SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION';


-- --------------------------------------------------------
-- Database
-- --------------------------------------------------------
CREATE DATABASE IF NOT EXISTS `microblog`
    /*!40100 DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci */;
USE `microblog`;


-- --------------------------------------------------------
-- Table: admin (administrators)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `admin` (
  `id` int NOT NULL AUTO_INCREMENT,
  `username` varchar(50) NOT NULL,
  -- Werkzeug 3.x pbkdf2:sha256:600000 hashes are ~102 chars; 256 leaves room for future scrypt/argon2
  `password` varchar(255) NOT NULL,
  `email` varchar(200) NOT NULL DEFAULT '' COMMENT 'Email address used for password reset',
  -- Incremented on every password change: invalidates previously issued reset links
  `token_version` int NOT NULL DEFAULT 0 COMMENT 'Password-reset token version',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_username` (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: article (posts)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `article` (
  `id` int NOT NULL AUTO_INCREMENT,
  `title` varchar(500) NOT NULL,
  `content` mediumtext NOT NULL,
  `status` varchar(20) DEFAULT 'draft',
  `create_time` varchar(50) DEFAULT NULL,
  `update_time` varchar(50) DEFAULT NULL,
  `vote_num` int DEFAULT '0',
  `is_pinned` tinyint(1) NOT NULL DEFAULT '0' COMMENT 'Pinned to the top of the home list',
  `category_id` int DEFAULT NULL COMMENT 'Category ID',
  `seo_description` varchar(300) NOT NULL DEFAULT '' COMMENT 'SEO description (auto-generated when empty)',
  `seo_keywords` varchar(300) NOT NULL DEFAULT '' COMMENT 'SEO keywords (auto-generated when empty)',
  PRIMARY KEY (`id`),
  KEY `idx_status` (`status`),
  KEY `idx_category_id` (`category_id`),
  KEY `idx_create_time` (`create_time`),
  KEY `idx_status_cat_time` (`status`, `category_id`, `create_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: category
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `category` (
  `id` int NOT NULL AUTO_INCREMENT,
  `cat_name` varchar(60) NOT NULL COMMENT 'Category name',
  `tag_text` varchar(60) DEFAULT '' COMMENT 'Tags',
  `create_time` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_cat_name` (`cat_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: comment
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `comment` (
  `id` int NOT NULL AUTO_INCREMENT,
  `article_id` int DEFAULT NULL,
  `username` varchar(50) DEFAULT 'Guest',
  `content` text NOT NULL,
  `create_time` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_article_id` (`article_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: reply
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `reply` (
  `id` int NOT NULL AUTO_INCREMENT,
  `comment_id` int DEFAULT NULL,
  `username` varchar(50) DEFAULT 'Guest',
  `content` text NOT NULL,
  `create_time` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_comment_id` (`comment_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: banner (carousel)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `banner` (
  `id` int NOT NULL AUTO_INCREMENT,
  -- UUID + secure_filename can produce long paths; 500 prevents truncation
  `img_path` varchar(500) NOT NULL COMMENT 'Image storage path',
  `link_url` varchar(500) DEFAULT '' COMMENT 'Click-through URL',
  `title` varchar(100) DEFAULT '' COMMENT 'Banner title',
  `desc_text` varchar(200) DEFAULT '' COMMENT 'Banner description',
  `sort` int DEFAULT '0' COMMENT 'Sort order; higher appears first',
  `create_time` varchar(50) DEFAULT NULL,
  `update_time` varchar(50) DEFAULT NULL COMMENT 'Last edit / take-down / enable time',
  `is_active` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Shown on home page: 1 shown, 0 taken down',
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: site_setting (single row)
-- Split from site_config since v1.3.6: site name / favicon / Logo /
-- background / comment switches / sidebar style.
-- Existing databases are migrated automatically at app startup
-- (app/database.py _migrate_site_config_split), which also drops site_config;
-- this script no longer creates that legacy table.
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `site_setting` (
  `id` int NOT NULL AUTO_INCREMENT,
  `site_name` varchar(100) NOT NULL DEFAULT 'My Blog',
  `favicon_path` varchar(200) DEFAULT 'static/favicon.ico',
  `logo_path` varchar(200) DEFAULT '' COMMENT 'Site Logo image URL (shown in navbar; oversized uploads are auto-resized)',
  `bg_style` varchar(50) DEFAULT 'bg1' COMMENT 'Background style: built-in bg1~bg10/vdysjx/bg13 or custom',
  `bg_custom` varchar(500) DEFAULT '' COMMENT 'Custom background image URL (effective when bg_style=custom)',
  `comments_enabled` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Master comment switch (0=off; new comments/replies blocked site-wide)',
  `rss_enabled` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'RSS feed switch',
  `atom_enabled` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Atom feed switch',
  `sidebar_style` varchar(20) NOT NULL DEFAULT 'book' COMMENT 'Sidebar category style (book=tree / classic=arrows)',
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: login_history (one row per successful/failed login)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `login_history` (
  `id` int NOT NULL AUTO_INCREMENT,
  `username` varchar(100) NOT NULL COMMENT 'Login account',
  `ip` varchar(100) NOT NULL COMMENT 'Source IP',
  `success` tinyint(1) NOT NULL DEFAULT '0' COMMENT 'Whether login succeeded',
  `create_time` varchar(50) NOT NULL COMMENT 'Login time (UTC)',
  PRIMARY KEY (`id`),
  KEY `idx_login_history_time` (`create_time`),
  KEY `idx_login_history_ip_user` (`ip`, `username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: system_settings (single row)
-- Timezone, runtime parameters and SMTP mail config; empty values
-- fall back to environment variables.
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `system_settings` (
  `id` int NOT NULL AUTO_INCREMENT,
  `timezone` varchar(100) NOT NULL DEFAULT 'UTC' COMMENT 'Site default timezone (IANA name)',
  `follow_browser_tz` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Follow visitor browser timezone',
  `page_size` int DEFAULT NULL COMMENT 'Items per page (empty = use env var)',
  `log_level` varchar(20) DEFAULT '' COMMENT 'Log level (empty = use env var)',
  `log_format` varchar(20) DEFAULT '' COMMENT 'Log format (empty = use env var)',
  `slow_request_ms` int DEFAULT NULL COMMENT 'Slow-request threshold (ms)',
  `slow_query_ms` int DEFAULT NULL COMMENT 'Slow-SQL threshold (ms)',
  `static_max_age` int DEFAULT NULL COMMENT 'Static-asset cache seconds',
  `session_lifetime` int DEFAULT NULL COMMENT 'Session lifetime (seconds)',
  `reset_token_max_age` int DEFAULT NULL COMMENT 'Password-reset token lifetime (seconds)',
  `auto_schema_migrate` tinyint(1) DEFAULT NULL COMMENT 'Migrate database automatically on startup',
  `allow_schema_ahead` tinyint(1) DEFAULT NULL COMMENT 'Allow database version newer than program version',
  `cookie_secure` tinyint(1) DEFAULT NULL COMMENT 'Send session cookie over HTTPS only',
  `mail_host` varchar(200) DEFAULT '' COMMENT 'SMTP server',
  `mail_port` int DEFAULT 587 COMMENT 'SMTP port',
  `mail_user` varchar(200) DEFAULT '' COMMENT 'SMTP username',
  `mail_password` varchar(200) DEFAULT '' COMMENT 'SMTP password / authorization code (stored Fernet-encrypted)',
  `mail_from` varchar(200) DEFAULT '' COMMENT 'Sender email',
  `mail_use_ssl` tinyint(1) NOT NULL DEFAULT '0' COMMENT 'Use SSL (465)',
  `mail_use_tls` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Use STARTTLS (587)',
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: about_profile (About-me profile, single row)
-- Split from site_config since v1.3.6
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `about_profile` (
  `id` int NOT NULL AUTO_INCREMENT,
  `about_avatar` varchar(500) DEFAULT '' COMMENT 'About-page avatar URL (/static upload or http(s) external link)',
  `about_bio` text COMMENT 'About-page biography (plain text, line breaks preserved)',
  `about_email` varchar(200) DEFAULT '' COMMENT 'About-page contact email',
  `about_github` varchar(200) DEFAULT '' COMMENT 'About-page GitHub URL',
  `about_homepage` varchar(200) DEFAULT '' COMMENT 'About-page homepage URL',
  `about_nickname` varchar(100) DEFAULT '' COMMENT 'About-page nickname (article-detail byline)',
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: vote_log (like records, anti-spam)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `vote_log` (
  `id` int NOT NULL AUTO_INCREMENT,
  `article_id` int DEFAULT NULL,
  `ip` varchar(100) DEFAULT NULL,
  `create_time` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_article_ip` (`article_id`, `ip`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: login_attempt (login-failure counts, brute-force protection)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `login_attempt` (
  `id` int NOT NULL AUTO_INCREMENT,
  `ip` varchar(100) NOT NULL,
  `username` varchar(100) NOT NULL,
  `fail_count` int NOT NULL DEFAULT '0',
  `lock_until` int NOT NULL DEFAULT '0',
  `update_time` varchar(50) DEFAULT NULL COMMENT 'Most recent failed-login time',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_ip_username` (`ip`, `username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: rate_limit (generic rate limits for comments/replies/likes/reset)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `rate_limit` (
  `id` int NOT NULL AUTO_INCREMENT,
  `ip` varchar(100) NOT NULL,
  `action` varchar(50) NOT NULL,
  `create_time` varchar(50) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_ip_action` (`ip`, `action`),
  -- Lazy cleanup filters by (action, create_time); without this index cleanup degrades to a full table scan
  KEY `idx_action_time` (`action`, `create_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: rate_limit_counter (one row per IP + action; conditional DB
-- updates enforce the threshold under concurrency)
-- --------------------------------------------------------
CREATE TABLE IF NOT EXISTS `rate_limit_counter` (
  `id` int NOT NULL AUTO_INCREMENT,
  `action` varchar(50) NOT NULL,
  `ip` varchar(100) NOT NULL,
  `window_start` varchar(50) NOT NULL,
  `count` int NOT NULL DEFAULT '1',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_action_ip` (`action`, `ip`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Table: schema_version (migration history; versioned framework added in v1.3.6)
-- --------------------------------------------------------
-- One row appended per applied migration level; version is the primary key
-- (one row per version). The current database version is the semantically
-- highest version in this table (1.3.10 > 1.3.6).
CREATE TABLE IF NOT EXISTS `schema_version` (
  `version` varchar(20) NOT NULL COMMENT 'Applied schema release number',
  `applied_time` varchar(50) DEFAULT NULL COMMENT 'Applied time',
  `note` varchar(255) NOT NULL DEFAULT '' COMMENT 'Migration description (from the migration registry)',
  PRIMARY KEY (`version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- --------------------------------------------------------
-- Seed data
-- --------------------------------------------------------
-- One default row for each single-row config table.
-- A fresh install creates the latest schema directly, and schema_version is
-- stamped with the current release.
-- INSERT IGNORE makes the script repeatable: re-import neither aborts on
-- duplicate keys nor overwrites existing configuration.
INSERT IGNORE INTO `site_setting` (`id`, `site_name`, `favicon_path`)
VALUES (1, 'My Blog', 'static/favicon.ico');
INSERT IGNORE INTO `about_profile` (`id`) VALUES (1);
INSERT IGNORE INTO `system_settings` (`id`) VALUES (1);
INSERT IGNORE INTO `schema_version` (`version`, `applied_time`, `note`)
VALUES ('1.4.0', DATE_FORMAT(UTC_TIMESTAMP(), '%Y-%m-%dT%H:%i:%SZ'), 'fresh install created the latest schema directly');

-- WARNING: no initial admin account is inserted here (avoid plaintext passwords).
-- Create an administrator using one of the following methods:
--
-- Option A: generate a hash with Python, then INSERT it
--   docker exec -it microblog-web python -c "from werkzeug.security import generate_password_hash as g; print(g('your_password'))"
--   mysql -uroot -p microblog -e "INSERT INTO admin (username, password) VALUES ('admin', '<hash printed above>')"
--
-- Option B: start once in SQLite mode (set BLOG_INIT_ADMIN_PWD); the app creates
--   the admin automatically, then export and import into MySQL.
--
-- Option C (testing only): use a temporary plaintext placeholder (login fails;
--   the row only reserves the account)
--   INSERT INTO admin (username, password) VALUES ('admin', 'must_replace_me');


/*!40014 SET FOREIGN_KEY_CHECKS=IFNULL(@OLD_FOREIGN_KEY_CHECKS, 1) */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40111 SET SQL_NOTES=IFNULL(@OLD_SQL_NOTES, 1) */;
