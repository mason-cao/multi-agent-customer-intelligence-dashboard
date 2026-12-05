# Nova Core Frontend

React, TypeScript, Vite, Tailwind CSS, Recharts, and TanStack Query frontend for Nova Core.

```bash
npm install
npm run dev
```

Owner access is set up from the Workspaces screen by default. Use **Start Demo
Workspace** to explore without owner access, or **Owner Mode** to create or
enter the owner passcode.

The owner passcode is entered in the browser and kept in local storage. It is
never read from build-time environment variables, which would publish it in
the JavaScript bundle.

The frontend sends admin and workspace credentials through `src/api/client.ts`.
