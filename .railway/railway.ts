// Railway infrastructure as code: one service, one volume.
// Preview with `railway config plan`, apply with `railway config apply`.
// See docs/deploy-railway.md.
import { defineRailway, github, preserve, project, service, volume } from "railway/iac";

export default defineRailway(() => {
  // Without the region, apply would clear it on the live volume, a destructive change.
  const saves = volume("saves", { sizeMB: 3072, region: "us-west2" });

  const web = service("web", {
    source: github("fbasas/baseball-sim-tui", { branch: "main" }),
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/api/health",
    healthcheckTimeout: 60,
    replicas: 1, // SQLite on a volume: never more than one
    deploy: {
      sleepApplication: true, // idle costs nothing; the next visit wakes it
      restartPolicyType: "ON_FAILURE",
      drainingSeconds: 65, // lets an AI call under way finish, so it isn't paid for twice
    },
    volumeMounts: { "/data": saves },
    // Set in the dashboard, never here. Without the key there is no AI announcer.
    // Without the ElevenLabs key there is no ballpark voice.
    env: {
      APP_PASSWORD: preserve(),
      ANNOUNCER_API_KEY: preserve(),
      ANNOUNCER_DAILY_CAP: preserve(),
      ELEVENLABS_API_KEY: preserve(),
      ELEVENLABS_VOICE_ID: preserve(),
      SPEECH_DAILY_CAP: preserve(),
    },
  });

  return project("baseball-radio", { resources: [web, saves] });
});
