"""Standard Infratel agreement templates (placeholders use {{double_braces}})."""

COMMON_HEAD = """<h1>{{title}}</h1>
<p><strong>Contract No.:</strong> {{contract_number}} &nbsp; <strong>Date:</strong> {{today}}</p>
<p>This agreement is made between <strong>Infratel Limited</strong> (“Infratel”) and <strong>{{company_name}}</strong>
({{account_region}}, {{account_country}}) (“the Customer”), represented by {{contact_name}}, {{contact_title}}.</p>"""

MSA = COMMON_HEAD + """
<h2>1. Services</h2><p>Infratel shall provide the following services to the Customer:</p>{{services_list}}
<h2>2. Term</h2><p>This agreement is effective from {{effective_date}} until {{expiry_date}} ({{term_months}} months) and renews
only by written agreement or where auto-renewal is expressly enabled ({{auto_renew}}).</p>
<h2>3. Fees</h2><p>The annual contract value is {{currency}} {{acv}}, invoiced in accordance with the billing schedule agreed with Infratel Finance. {{discount_clause}}</p>
<h2>4. Service Levels</h2><p>{{sla_terms}}</p>
<h2>5. Confidentiality and Data Protection</h2><p>Each party shall keep the other's confidential information secret and shall process personal data only in line with applicable data protection legislation.</p>
<h2>6. Liability</h2><p>Liability is limited to the fees paid in the twelve months preceding the claim, save for liability that cannot lawfully be limited.</p>
<h2>7. Termination</h2><p>Either party may terminate on 90 days' written notice, or immediately for material breach not remedied within 30 days.</p>
<h2>8. Governing Law</h2><p>This agreement is governed by the laws of the Republic of Zambia.</p>
<p>Signed for Infratel and for {{company_name}} by the authorised signatories recorded in the Nexus 360 e-signature log.</p>"""

SLA = COMMON_HEAD + """
<h2>1. Scope</h2><p>This Service Level Agreement applies to the services below, supplied to {{company_name}}:</p>{{services_list}}
<h2>2. Service Commitments</h2><p>{{sla_terms}}</p>
<h2>3. Measurement and Reporting</h2><p>Availability is measured monthly by Infratel's monitoring systems. A service report is issued to the Customer within five business days of month end.</p>
<h2>4. Service Credits</h2><p>Where a committed service level is missed, the Customer is entitled to service credits calculated on the monthly charge for the affected service, as set out in the Schedule of Credits.</p>
<h2>5. Exclusions</h2><p>Scheduled maintenance notified at least 5 days in advance, force majeure, and faults caused by Customer equipment are excluded.</p>
<h2>6. Term</h2><p>Effective {{effective_date}} to {{expiry_date}}. Annual value: {{currency}} {{acv}}.</p>"""

ADDENDUM = COMMON_HEAD + """
<h2>1. Purpose</h2><p>This Addendum amends the existing agreement between Infratel and {{company_name}}.</p>
<h2>2. Changes</h2><p>The following additional / changed services apply from {{effective_date}}:</p>{{services_list}}
<h2>3. Commercial Terms</h2><p>Additional annual value: {{currency}} {{acv}}. {{discount_clause}}</p>
<h2>4. Service Levels</h2><p>{{sla_terms}}</p>
<h2>5. General</h2><p>All other terms of the original agreement remain in full force. In case of conflict this Addendum prevails.</p>"""

NDA = COMMON_HEAD + """
<h2>1. Confidential Information</h2><p>“Confidential Information” means all non-public technical, commercial and financial information disclosed by either party, including data centre designs, security architecture, pricing and customer data.</p>
<h2>2. Obligations</h2><p>The receiving party shall use Confidential Information only to evaluate or perform business between the parties, protect it with at least reasonable care, and not disclose it to third parties without written consent.</p>
<h2>3. Term</h2><p>Effective {{effective_date}}; obligations survive for five (5) years after disclosure, or indefinitely for trade secrets.</p>
<h2>4. Return of Information</h2><p>On request each party shall return or securely destroy the other's Confidential Information.</p>
<h2>5. Governing Law</h2><p>The laws of the Republic of Zambia govern this agreement.</p>"""

DEFAULT_TEMPLATES = [
    ("Master Service Agreement (standard)", "msa", MSA),
    ("Service Level Agreement (standard)", "sla", SLA),
    ("Addendum — additional services", "addendum", ADDENDUM),
    ("Mutual Non-Disclosure Agreement", "nda", NDA),
]

DEFAULT_SLA_TERMS = {
    "msa": "Network and data-centre services are committed at 99.9% monthly availability with a 4-hour response time for critical (P1) incidents.",
    "sla": "Colocation power and cooling 99.99% · Internet connectivity 99.9% · Cloud compute 99.95% · P1 response 1 hour, restoration target 4 hours · P2 response 4 hours.",
    "addendum": "Service levels follow the original agreement unless stated otherwise in this Addendum.",
    "nda": "",
}
