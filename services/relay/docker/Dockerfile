# Test and development image for the relay, never deployed. Hostinger runs PHP 8.2 or newer with
# these extensions; the build arg picks the version so CI can test the oldest and newest.
ARG PHP_VERSION=8.2
FROM php:${PHP_VERSION}-cli
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends unzip > /dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && docker-php-ext-install -j"$(nproc)" pdo_mysql \
 && php -m | grep -qx sodium && php -m | grep -qx openssl && php -m | grep -qx mbstring
COPY --from=composer:2 /usr/bin/composer /usr/bin/composer
WORKDIR /relay
