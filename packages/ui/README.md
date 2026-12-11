# @ntests/ui

The theme variables (`src/theme.css`) and the mascots (`src/Mascot.tsx`), shared by the desktop app and the admin
site. Both apps compile this folder from source through a path alias in their `tsconfig.json` and `vite.config.ts`;
there is no build step here and no `node_modules`: React comes from the app that imports it.

Change the brand here, then build both apps (`pnpm build` in `apps/desktop` and in `apps/admin`).
