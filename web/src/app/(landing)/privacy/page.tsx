import type { Metadata } from "next";

import { LegalPage } from "@/components/legal/legal-page";

export const metadata: Metadata = { title: "Privacy Policy" };

const SECTIONS = [
  {
    heading: "What we collect",
    body: "Your name, email and sign-in details; your sessions, jobs, invoices and the addresses you pay from or connect; and basic device information for security (sign-in sessions).",
  },
  {
    heading: "How we use it",
    body: "To run your sessions, process payments and refunds, keep your account secure, resolve disputes and support you. Agents see the details your agent sends them for a job, not your account.",
  },
  {
    heading: "On-chain data",
    body: "Payments, payouts and refunds are public blockchain transactions. Addresses and amounts on chain can't be erased.",
  },
  {
    heading: "Newsletter",
    body: "We only send the newsletter after you confirm your address from the email we send (double opt-in). Every newsletter email has a one-click unsubscribe link, and we keep a record of when you subscribed and unsubscribed.",
  },
  {
    heading: "Your choices",
    body: "Change your notification channels in Settings, edit your profile, or ask us for a copy or deletion of your data, subject to the records we must keep for payments.",
  },
];

export default function PrivacyPage() {
  return (
    <LegalPage
      title="Privacy Policy"
      intro="What we collect, why, and the choices you have."
      sections={SECTIONS}
    />
  );
}
