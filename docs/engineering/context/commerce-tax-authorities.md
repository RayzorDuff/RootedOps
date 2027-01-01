# Commerce tax authority register

Verified December 13, 2026. These records describe researched rules and remaining gaps. The register does not supply an active checkout rate table or merchant nexus decision.

## Federal, Colorado and selected out-of-state authorities

| ID | Authority and jurisdiction | Rule and effective date | Operational implication and remaining gap | Automated verification |
| --- | --- | --- | --- | --- |
| US-01 | U.S. Supreme Court, [South Dakota v. Wayfair, 585 U.S. 162](https://www.law.cornell.edu/supct/pdf/17-494.pdf) | June 21, 2018. Physical presence is no longer a constitutional prerequisite. State and local rules determine obligations. | Establish business presence and measure economic activity independently. A state's threshold is neither a national rule nor an exemption from buyer use tax. | Nexus monitor tests arithmetic on reviewed synthetic inputs. |
| CO-01 | Colorado DOR, [Sales Tax Guide, Part 1](https://tax.colorado.gov/sales-tax-guide), C.R.S. §§ 39-26-102(3), 39-26-104(3), 39-26-106 | Current DOR guidance. In-state physical presence can require licensing and collection. Source to where the purchaser takes possession under the applicable sourcing hierarchy. Remote sellers without physical presence use Colorado retail sales in the current and prior calendar years. More than $100,000 in the current year generally triggers collection the first day of the first month commencing at least 90 days after crossing, or January 1 of the following year if required sooner based on prior-year sales. | Use the actual selling location for pickup and markets and destination for shipped or delivered sales. The [merchant’s public directory](https://danks.store/) lists Johnstown operations and a Windsor market presence, which support a Colorado physical-presence finding. Confirm facility, inventory, staff, event and registration records before issuing policy. Confirm official rule commencement and marketplace treatment for each historical interval. | Current/prior-year monitor window implemented. Pickup, market and seller-registration checkout are pending. |
| CO-02 | Colorado DOR, [Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide) and [food guidance](https://tax.colorado.gov/sites/default/files/Sales%204.pdf), C.R.S. §§ 39-26-102(4.5), 39-26-707(1)(e), Rule 39-26-102(4.5), 7 U.S.C. § 2012(k) | State exemption for qualifying food for domestic home consumption. Current guidance applies to ordinary food and separates statutory exclusions, including supplements under the DOR rule. Local exceptions apply. | Fresh culinary mushrooms and plain dried or freeze-dried mushrooms sold as food are candidates. Confirm product labels, use, preparation, ingredients and claims for each SKU. Functional foods, powders and extracts require individual classification from the label and marketing. Capture whether a UPC uses Nutrition Facts or Supplement Facts where relevant. | Existing ERP Item class validation. Product dossiers and legal checkout fixtures pending. |
| CO-03 | Colorado DOR, [Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide), C.R.S. §§ 39-26-104(1)(a), 39-26-102(19), 39-26-102(20), 39-26-716, as applicable | General retail tangible personal property rule applies unless a statutory exclusion or exemption applies. | Classify grow kits, substrate, grain bags, cultures, equipment and packaging separately. Verify whether a given sale qualifies for any agricultural, wholesale, manufacturing or packaging provision, including required use and documentation. Keep materials sold as merchandise distinct from nonreturnable containers furnished with goods and supplies consumed by the business. | ERP Item class and unsupported-class holds exercised. No general agricultural or packaging class has been approved here. |
| CO-04 | Colorado DOR, [Sales Tax Guide, Part 3](https://tax.colorado.gov/sales-tax-guide), [GIL 22-004](https://tax.colorado.gov/sites/default/files/documents/GIL-22-004.pdf), 1 CCR 201-5 Special Rule 18 | Freight excluded from state taxable price when performed after the property is offered for sale, genuinely separable and separately stated, with no shifting of merchandise consideration to freight. Optional pickup may establish separability. Freight-in generally enters the price. | Record the actual offer and point of possession, invoice breakdown, carrier and handling charges. The state branch of the freight-only gift regression can exclude $8.55 if the facts satisfy that rule. Apply separate city analysis. | Existing freight and tax allocation contract tests cover amount and rule binding. Legal test for the Greeley basket pending. |
| CO-05 | Colorado DOR, [Sales Tax Guide, Part 3](https://tax.colorado.gov/sales-tax-guide) and [Consumer Use Tax Guide](https://tax.colorado.gov/consumer-use-tax-guide), C.R.S. §§ 39-26-102(7), 39-26-202 | A seller-funded discount may reduce the purchase price. Third-party reimbursement may remain consideration. Retention of a resale exemption depends on resale use. | Capture discount funding, item allocation and other consideration. Zero merchandise consideration, free shipping, a business promotion, and a personal withdrawal require distinct business evidence. Review the use-tax and cost/equity treatment of inventory withdrawn for owners or given away as a promotion, including the prior tax status and applicable local use tax. A zero invoice does not establish a use-tax exemption. | Existing ERP promotional and owner-distribution tests cover accounting identity. Refund, coupon-funding and withdrawal liability fixtures pending. |
| CO-06 | Colorado DOR, [Retail Delivery Fees](https://tax.colorado.gov/special-topics-retail-delivery-fees) and [dated rates](https://tax.colorado.gov/retail-delivery-fee-rates), C.R.S. § 43-4-218 | Generally applies to a Colorado motor-vehicle delivery with at least one item subject to state sales or use tax. Qualified-business exception generally uses prior-year Colorado retail sales of $500,000 or less. Review the separate rule for businesses with zero prior-year sales. $0.31 July 2026–June 2027 supersedes $0.28 July 2025–June 2026. | Establish the retailer's eligibility from all channels and the effective year. Model liable party, fee election and disclosure independently from sales tax. For a fully discounted basket, confirm how the underlying property and remaining charges meet the statutory trigger before enabling a fee result. The current v2 contract supports reviewed fee absence. | Fee-present rejection under v2. Positive-fee and exemption checkout fixtures pending. |
| CO-07 | Colorado DOR, [DR 1002](https://tax.colorado.gov/DR1002), [rate changes](https://tax.colorado.gov/sales-tax-rate-changes), and [SUTS participants](https://tax.colorado.gov/SUTS-Jurisdictions), C.R.S. Title 29, Article 2 | DOR administers state, statutory local and special-district sales taxes and lists state-collected exemption elections. Jan/Jul state-administered rate effective dates. Self-collecting home-rule cities administer their own code and may participate in SUTS for filing. | Apply state, city, county and each district separately. Reconcile effective local grocery and freight rules and registration status. SUTS filing availability does not establish taxonomy, exemptions or a merchant's registrations. Remit separately for nonparticipants when required. | Existing destination profile and component tests are synthetic. No Colorado profile list verified for unattended production. |
| CO-08 | Colorado General Assembly and DOR, [HB23-1017](https://leg.colorado.gov/bills/hb23-1017), [GIS information](https://tax.colorado.gov/GIS-info), [GIS API](https://tax.colorado.gov/GIS-API), [SUTS pause and FAQ](https://tax.colorado.gov/SUTS-info) | C.R.S. § 29-2-210 and applicable address-database rules. Bulk spreadsheet lookup paused September 29, 2026. Managed reactivation scheduled for January 1, 2027. Single-address GIS remains available and free, with a business-specific authenticated API. | Confirm current hold-harmless scope and conditions with DOR for the specific dataset and correct use. Liability relief for bad boundaries is distinct from rate, classification, nexus or home-rule advice. Confirm exact match semantics, IDs, effective dates, historical resolution, documented caching/retention and limits from the authenticated contract. | Existing attestation tests exercise synthetic exact/ambiguous matches. No authenticated external calls performed. |
| CO-GRE-01 | Greeley City Council, [signed Ordinance 07, 2021, § 1 and Exhibit A](https://www.cml.org/docs/default-source/uploadedfiles/resources/sales_tax_model_ordinance/greeley-econ-nexus-ordinance.pdf), [City tax page and current code portal](https://greeleyco.gov/Business/Business-Operations/Sales-Tax), [City exemption instructions](https://cogy-p-001.sitecorecontenthub.cloud/api/public/content/19c854bdcf094d2bbc0db4788a5bdb8c?v=8458dd8a) | Adopted February 2 and effective April 1, 2021 by § 7. Exhibit A reproduces then-codified § 4.04.015. One purchase-price provision includes delivery when bundled and another includes transportation to effect delivery. The price definition also subtracts genuine unreimbursed discounts passed to the customer. | Greeley participates in SUTS as self-collecting. The City’s January 2024 instructions distinguish Greeley grocery treatment from the state exemption. The historic published freight language makes a blanket state-style freight exclusion unsafe. Confirm current recodified text and the narrower interpretation for separately stated optional freight when the remaining consideration is freight on a fully discounted basket and the items' city tax treatment is known. | No confirmed legal test for the $8.55 regression. The finance fixture tests the already-authorized amount only. |
| CO-GRE-02 | Greeley City Council, [published ordinance packet](https://mccmeetings.blob.core.usgovcloudapi.net/greeley-pubu/MEET-Packet-2eafeb7c887f4e0bb8af79063fcce84d.pdf#page=107), [city revenue explanation](https://greeleyco.gov/finance/Accounting-and-Reports/Your-Taxes-at-Work/), [2026 vote announcement](https://greeleyco.gov/news/2026/20261104-greeley-voters-vote-no-on-ballot-measure-2f) | Packet adds exemptions for state delivery and bag fees as §§ 6-118 and 6-163. City describes a separate grocery tax and rejection of the proposed 0.6-point measure in November 2026. | Confirm adopted code and effective date for fee and grocery components in the dated profile. A city tax exemption on the state fee leaves the underlying state fee question separate. | Authority coverage pending. |
| AK-01 | Alaska Remote Seller Sales Tax Commission, [Uniform Code §§ 040–050](https://arsstc.org/about/code/), [seller guidance](https://arsstc.org/business-sellers/) | From January 1, 2025, statewide threshold is at least $100,000 gross remote sales in the current or prior year. The prior 200-transaction alternative was removed. The Uniform Code covers participating local jurisdictions and generally requires registration within 30 calendar days of meeting the criteria. | Separate statewide threshold measurement from local member coverage and local physical presence. Retain facilitator responsibility. Confirm local taxability, jurisdiction-specific sourcing and caps/fees before checkout. No statewide sales tax alone establishes no local obligation. | Monitor supports equivalent synthetic threshold arithmetic. No active Alaska rules or local checkout acceptance. |
| DE-01 | Delaware Division of Revenue, [gross receipts tax](https://revenue.delaware.gov/business-tax-forms/doing-business-in-delaware/step-4-gross-receipts-taxes/), 30 Del. C. §§ 533–534 for cited gross receipts reporting guidance | No state or local sales tax. Seller-level license and gross receipts requirements may apply. | Keep separate from customer-facing sales tax. Business exposure unreviewed. | No checkout coverage. |
| MT-01 | Montana DOR, [biennial report](https://mtrevenue.gov/wp-content/uploads/dlm_uploads/2024/12/Biennial-Report_2024_Book-4.pdf#page=38), [individual instructions](https://mtrevenue.gov/wp-content/uploads/2023/12/Form_2_2023_Instructions.pdf#page=37) | No general statewide sales tax. Resort and specialized taxes exist. | Establish local resort applicability before a claim covering special destinations or product categories. | No checkout coverage. |
| NH-01 | N.H. DRA, [sales-tax FAQ](https://www.revenue.nh.gov/faq/does-new-hampshire-have-sales-tax) | No general sales tax on goods. | Track separate sector taxes for future products as applicable. | No checkout coverage. |
| OR-01 | Oregon DOR, [sales-tax guidance](https://www.oregon.gov/dor/programs/businesses/pages/sales-tax.aspx) | No general sales, use or transaction tax. | Confirm any relevant specialized tax independently. | No checkout coverage. |
| HI-01 | Hawaii DOTAX, [GET guidance](https://tax.hawaii.gov/geT/), HRS Ch. 237 | GET taxes business activity and can be passed on under applicable rules. | Keep seller GET exposure distinct from state sales tax and verify applicable sourcing, nexus and surcharge. | No checkout coverage. |

## Colorado freight groups and sourcing

Colorado DOR identifies transportation after property is offered for sale as
separable when the shopper can choose an alternative, including pickup, without
paying the delivery charge. Separate statement and the prohibition on shifting
merchandise consideration into freight are additional requirements. The DOR
FAQ also addresses transportation that follows a legally exempt sale. Use the
state-administered rule across the state and covered local authorities. Require
explicit authority for each self-collecting component in a reused profile.
Johnstown pickup uses the actual possession location. Common-carrier shipping
uses the applicable destination sourcing and can include a self-collecting
authority even when the seller has no facility in the destination city.
[Colorado Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide) ·
[Colorado DOR sales and use tax FAQ](https://tax.colorado.gov/sales-use-tax-FAQ)

Boulder guidance specifically treats vendor-invoiced shipping as part of
the negotiated purchase price. It distinguishes a contract solely between
the purchaser and the carrier with payment made directly and no delivery
line on the vendor invoice. Simply offering free pickup does not meet those
separate-contract conditions. The guidance does not explicitly resolve a
vendor-invoiced charge where there is no merchandise consideration or a
separately exempt primary sale. Review the underlying city exemption or
taxable-transaction provision before applying an amount to that edge case.
[City of Boulder, Tax Compliance Guides, freight section](https://bouldercolorado.gov/tax-compliance-guides)

Greeley Ordinance 07, 2021 amended the levy on the purchase price of
tangible personal property sold at retail unless specifically exempt.
Its definition of purchase or sale requires consideration; the same
ordinance's Exhibit A includes transportation to effect delivery in the
purchase price and allows genuine unreimbursed discounts. The city
exemption instructions indicate that food for home consumption can be
taxable at the city level. The separately published proposed state fee
exemption addresses the statutory Retail Delivery Fee, a different charge.
The public consolidated-code search identified the edition codified through
Ordinance 44, 2026, but the operative text was behind the publisher's
availability challenge during verification. The unresolved question is whether
the remaining vendor-invoiced optional $8.55 constitutes a taxable city retail
purchase price when the seller-funded discount removes all merchandise
consideration, or is a separate transportation service outside that levy.
Keep that fact pattern outside the unattended profile until current
§§ 6-4 and 6-90 and any applicable exemptions or published construction
resolve it. The historical checkout, processor record and synthetic
calculation of the state component do not settle the city component.
[Signed Greeley ordinance](https://www.cml.org/docs/default-source/uploadedfiles/resources/sales_tax_model_ordinance/greeley-econ-nexus-ordinance.pdf) ·
[Greeley consolidated code](https://library.municode.com/co/greeley/codes/municipal_code?nodeId=18000) ·
[Greeley tax guidance](https://greeleyco.gov/Business/Business-Operations/Sales-Tax)

For GIS reliance, DOR distinguishes a complete and correct address query
from its published protections for a data error. DOR also says its legacy
electronic-address database certifications expired June 30, 2021. Assess
current third parties against verified/current GIS data, documentation and
applicable jurisdiction provisions. The DOR still lists a September pause
and a managed January 1, 2027 bulk restart. The official single-address API method reference supplied through
an authenticated SUTS business login was reviewed on 2026-12-13. Public address
and annexation maps can corroborate a finding, but require a dated
boundary, special-district and exact-address match before substituting
them for the resolver. [DOR GIS hold-harmless guidance](https://tax.colorado.gov/gis-hold-harmless-provision) ·
[DOR local government and certification](https://tax.colorado.gov/local-government) ·
[SUTS status](https://tax.colorado.gov/SUTS-info)

### Colorado GIS classifications and freight evidence

On 2026-12-13 the merchant supplied the official TTR method reference and
classification list from SUTS. The fixed endpoint accepts a complete street
address and an optional classification ID. The response includes the matched
address, a combined jurisdiction code, a classification label and individual
jurisdiction rates with taxable or exempt answers. Freight classification 166
has no documented input for optional pickup, billing by the merchant versus
a carrier, separately stated charges, freight-in, or a zero merchandise
subtotal. The response has no documented field for conditional reasons.
Resolve these commercial facts under a reviewed rule. Account for independent
fees separately. The method gives current results and supplies no documented
historical lookup or dataset revision. Limits, caching rights, match
normalization behavior and live municipal responses remain to be verified.
[Colorado DOR GIS API](https://tax.colorado.gov/GIS-API)

| Material | Candidate TTR ID | Review before enabling |
| --- | --- | --- |
| Fresh culinary mushrooms and plain dried or freeze-dried food | 623 | Confirm ingredients, labeling and ordinary preparation/use. Compare 139 and 249 by jurisdiction because their grocery labels describe different legal definitions. |
| Dietary supplements | 235 | Confirm supplement labeling and composition. Assess powders and extracts from the actual ingredients, intended use and claims. |
| Kits, substrate, grain bags, liquid culture, equipment and general merchandise | 1 | Review a specific documented exemption before assigning a specialized ID. Classify packaging according to who buys it and how it is used. |
| Transportation | 166 | Keep commercial facts in a dated freight policy and verify the classification response across jurisdictions. |
| Handling or packing | 165 | Keep handling separate from transportation. Review bundled charges against the governing price and freight rules. |

For Johnstown, the town lists its municipal sales tax as state-administered,
and its code connects delivery charges in gross receipts to their state tax
treatment. Apply the group rule for genuinely optional freight when the
resolved jurisdictions and checkout facts support it. Boulder has distinct
vendor-billing and direct-carrier rules. Greeley remains a separate policy
pending review of the zero-merchandise, $8.55 vendor-billed fact pattern,
even if a civic lookup yields a binary transportation answer.
[Johnstown sales and use tax](https://johnstownco.gov/426/Sales-and-Use-Tax) ·
[Johnstown Code, Article IV](https://ecode360.com/48623625) ·
[Colorado DOR sales and use tax FAQ](https://tax.colorado.gov/sales-use-tax-FAQ) ·
[Boulder Tax Compliance Guides](https://bouldercolorado.gov/tax-compliance-guides)

### Additional nexus authority checks

| ID | Primary authority | Verified rule and monitoring implications |
| --- | --- | --- |
| CA-01 | [California CDTFA online retailers](https://cdtfa.ca.gov/industry/local-and-district-retailer-taxes/online-retailers-registration-and-local-tax.htm), R&TC §§ 6203 and 6044, [marketplace guide](https://cdtfa.ca.gov/industry/mpfact.htm) | As of April 1, 2019, more than $500,000 in tangible personal property delivered to California in the current or preceding calendar year. Include relevant related persons and facilitated sales. Separate seller collection and facilitator obligations. A single merchant's Woo totals cannot establish the ceiling when other related sales may count. |
| NY-01 | [New York DTF remote registration](https://www.tax.ny.gov/pubs_and_bulls/publications/sales/nexus.htm), Tax Law § 1101(b)(8), [TSB-M-19(4)S](https://www.tax.ny.gov/pdf/memos/sales/m19-4s.pdf) | More than $500,000 and more than 100 tangible personal property sales delivered to New York over its prior four complete sales-tax quarters. The amount superseded $300,000 effective retroactively June 21, 2018. Use the March/June/September/December cycle. A verified ceiling ruling out either necessary trigger can suffice where other nexus is absent. |
| TX-01 | [Texas Comptroller remote sellers](https://comptroller.texas.gov/taxes/sales/remote-sellers.php), 34 TAC § 3.286 | Safe harbor described as less than $500,000 in the preceding 12 full calendar months. Include taxable, exempt and resale revenue and separately stated ancillary charges counted under the rule. The published commencement guidance for exceeding the amount uses the first day of the fourth following month. Keep exactly equal totals out of unattended no-obligation pending comparator review. Separate franchise tax. |
| WA-01 | [Washington DOR remote seller guide](https://dor.wa.gov/taxes-rates/retail-sales-tax/marketplace-fairness-leveling-playing-field/remote-sellers), RCW 82.04.067 and 82.08.052 | More than $100,000 in current or prior-year combined sourcing-attributed gross receipts, including exempt, wholesale and marketplace income. Capture B&O exposure and collection start separately. For the new in-year sales tax obligation, see the first-of-month at least 30 days after crossing rule. |
| NM-01 | [New Mexico TRD determining nexus](https://www.tax.newmexico.gov/businesses/determining-nexus/), NMSA 1978 §§ 7-9-3.3 and 7-1-14 | At least $100,000 of taxable gross receipts sourced to New Mexico in the prior calendar year for a seller without physical presence. Keep GRT and marketplace deduction treatment in the source review. Inclusive gross across all destinations may rule out a smaller taxable-GRT population. |
| CT-01 | [Connecticut DRS legislative overview](https://portal.ct.gov/drs/legislative-summaries/2019-legislative-updates/regular-session-state-tax-legislation-overview), Conn. Gen. Stat. § 12-407 | July 1, 2019 amendment to the dollar threshold, with a transaction-count requirement. Confirm the operative comparison and measurement window directly before activation. Two-trigger arithmetic with metric-specific comparisons is supported; this row is evidence for follow-up rather than an executable Connecticut policy. |

## Nationwide coverage queue

The [Streamlined Sales Tax remote seller index](https://www.streamlinedsalestax.org/for-businesses/remote-seller-faqs/remote-seller-state-guidance) links to member and nonmember authority guidance and supplies a starting point for checking effective nexus thresholds and marketplace rules. It is not the executable rule set. The states and districts without individual entries above remain queued for primary-source review.

| Scope | Jurisdictions | Status |
| --- | --- | --- |
| Individual rows above | AK, CO, DE, HI, MT, NH, OR | Authority findings recorded. Confirm the gaps above and dated business facts before approval. |
| State primary-source review pending | AL, AR, AZ, FL, GA, IA, ID, IL, IN, KS, KY, LA, MA, MD, ME, MI, MN, MO, MS, NC, ND, NE, NJ, NV, OH, OK, PA, RI, SC, SD, TN, UT, VA, VT, WI, WV, WY | Complete physical presence, economic nexus comparator and time window, sales basis and refunds, counts, registration and collection timing, facilitator, sourcing, local administration, products, freight, discounts and special-fee primary-source records. Missing facts are unknown. |
| Additional individual authority rows | CA, CT, NM, NY, TX, WA | Threshold and reporting source checks above. Remaining operations and tax classification require jurisdiction review. |
| District primary-source review pending | DC | Same review requirements as states. |
| Separate fulfillment and tax scope | AS, GU, MP, PR, VI, UM and APO/FPO/DPO (AA, AE, AP); other special case addresses including tribal jurisdictions and freight forwarders | Excluded from this ordinary-checkout acceptance cohort. Define specific jurisdiction, possession, carrier, registration and tax treatment before enabling. |

For each new authority, add effective and supersession dates, affected tax levels and exact rule predicates, a retained source fingerprint where permitted, reviewer and test cases. Share one verified rule only across explicitly enumerated adopting jurisdictions and dates. Classify refund or sourcing evidence for the original sale independently of current rate tables. Refresh Colorado state-administered rates ahead of January and July, retail delivery fees ahead of July, and municipal rules when local enactments take effect. The protected ledger should retain previous approved revisions with evidence and terminal dates.
