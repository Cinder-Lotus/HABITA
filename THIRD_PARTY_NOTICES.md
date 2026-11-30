# Avisos de terceros

HABITA no se distribuye con una licencia de código abierto. Los componentes de terceros que contiene este repositorio conservan sus propias licencias, reproducidas a continuación.

## Componentes incluidos en este repositorio

### htmx 2.0.11

- Archivo: `core/static/core/vendor/htmx-2.0.11.min.js`, sin modificar. Es idéntico, byte a byte, a `dist/htmx.min.js` del paquete npm `htmx.org@2.0.11`, con SHA-256 `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717`.
- Licencia: Zero-Clause BSD (0BSD).

```text
Zero-Clause BSD
=============

Permission to use, copy, modify, and/or distribute this software for
any purpose with or without fee is hereby granted.

THE SOFTWARE IS PROVIDED “AS IS” AND THE AUTHOR DISCLAIMS ALL
WARRANTIES WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE
FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY
DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN
AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT
OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

### Tailwind CSS 4.3.5

- Archivo: `core/static/core/css/app.css`, generado con Tailwind CSS v4.3.5 a partir de `core/static_src/css/app.css`. Contiene estilos base y utilidades producidos por Tailwind y conserva su cabecera `tailwindcss v4.3.5 | MIT License`.
- Licencia: MIT.

```text
MIT License

Copyright (c) Tailwind Labs, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Dependencias que se instalan aparte (no incluidas)

pip las descarga de PyPI según `requirements/`. Cada paquete trae su propia licencia y sus avisos. Las licencias indicadas son las que declaran los metadatos de las versiones fijadas:

| Paquete | Versión | Licencia declarada |
| --- | --- | --- |
| Django | 5.2.19 | BSD-3-Clause |
| asgiref | 3.13.0 | BSD-3-Clause |
| sqlparse | 0.6.1 | BSD License |
| psycopg / psycopg-binary | 3.3.9 | LGPL-3.0-only (se usa como biblioteca, sin modificar) |
| pillow | 13.0.0 | MIT-CMU |
| tzdata | 2026.6 | Apache-2.0 |

Herramientas externas que el usuario instala por su cuenta y que no forman parte de este repositorio: PostgreSQL 18, con sus herramientas cliente, y FFmpeg 9.1, del que la aplicación solo ejecuta `ffprobe`. Cada una tiene su propia licencia.
