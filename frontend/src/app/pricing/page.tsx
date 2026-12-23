import { PublicHeader } from "../public-header";
import { PolicyLinks } from "../policy-links";
import { Pricing } from "./pricing";

export const metadata = { title: "Plans and pricing | Jaxfor Finance", description: "Compare annual USD plans, client capacity and monthly document charges." };

export default function PricingPage() {
  return <><PublicHeader marketing/><main><Pricing detailed/></main><PolicyLinks/></>;
}
