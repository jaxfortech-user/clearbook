export const policyVersion = "1";
export const operator = "[Legal Company Name]";
export const contact = "jaxfortech@gmail.com";
export const policies = {
  "/privacy-policy": "Privacy Policy",
  "/terms-of-service": "Terms of Service",
  "/data-processing": "Data Processing Agreement",
  "/cookie-policy": "Cookie Policy",
  "/security": "Security and Trust",
} as const;
export type PolicyPath = keyof typeof policies;
