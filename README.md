# The Wall Street Panza

Web de la liga de bolsa (clasificación, evolución, probabilidades, torneo, trofeos, sala de trofeos y récords).

- **Web:** se publica con GitHub Pages desde la rama `main`.
- **Motor:** `.github/workflows/update.yml` se ejecuta cada día de bolsa después del cierre de Wall Street. Entra en Investopedia, lee los 6 perfiles, añade la jornada a `index.html` y recalcula carteras y probabilidades.

## Puesta en marcha (una vez)
1. Settings → Secrets and variables → Actions → New repository secret:
   - `INVESTOPEDIA_EMAIL`
   - `INVESTOPEDIA_PASSWORD`
2. Settings → Pages → Source: *Deploy from a branch* → `main` / `(root)`.
3. Actions → *Actualizar liga* → *Run workflow* con `force = 1` para probarlo.

## Cosas manuales
- Trofeos ganados: añadir a `"trophies"` en los datos de `index.html`, p. ej.
  `{"winner": "JGCap", "trophy": "navidad", "name": "Copa Navidad 2026"}`.
- Nuevo equipo: añadirlo a `TEAMS` en `engine/update.py` y a `"players"` en los datos.
