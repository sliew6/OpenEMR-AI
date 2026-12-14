# Predetermined Change Control Plan: Clinical Diagnostic and Treatment Recommendation Software

|  |  |
| --- | --- |
| Document ID | \[PCCP document number\] |
| Version | 0.1, draft for regulatory review |
| Date | 2026-12-13 |
| Device | \[Device name\], clinical diagnostic and treatment recommendation software |
| Manufacturer | \[Manufacturer name and address\] |
| Submission | \[510(k), De Novo or PMA number and type\] |
| Guidance applied | FDA, Marketing Submission Recommendations for a Predetermined Change Control Plan for Artificial Intelligence-Enabled Device Software Functions (final guidance, August 2025) |
| Related documents | Software requirements, design description, risk management file, cybersecurity documentation, labeling |

Items in \[brackets\] are values the Manufacturer specifies before submission.

## 1. Introduction, device overview and intended use

### 1.1 Purpose

This plan describes the modifications the Manufacturer intends to make to the Device after authorization, the protocol used to develop, validate and implement each modification, and the assessment of the benefits and risks of those modifications. It is submitted as part of the marketing submission so that the modifications described here can be made without a new submission, provided they are made in accordance with this plan.

### 1.2 Device description

The Device is software that analyzes a patient's electronic health record and presents a ranked list of possible diagnoses and guideline-referenced treatment options, each with supporting evidence cited from the record and from named clinical sources. It is used by \[licensed clinicians in specified settings\]. The clinician reviews the output and makes every diagnostic and treatment decision. The Device does not place orders, write to the record, or act without clinician action.

The Device comprises these components, each identified by version in the release record:

- a language model, which generates the structured output;
- an embedding model and retrieval component, which select the relevant record and source passages;
- prompt templates, output structure and safety guardrails;
- clinical knowledge sources, which are version-controlled guideline and drug-reference content;
- an interface to the electronic health record using standard data exchange.

### 1.3 Intended use

&#91;Intended use statement and indications for use, as in the marketing submission.\] Every modification in this plan stays within that intended use and within those indications for use.

### 1.4 Scope of this plan

This plan covers only the modifications in section 2. Modifications not listed there, and every modification that would change the intended use or indications for use, are outside this plan and are handled under the Manufacturer's quality system and, where required, a new marketing submission. Modifications that do not require a marketing submission are controlled under design controls and are not part of this plan.

## 2. Description of modifications

Each modification below is specific, can be verified and validated, and is linked to the performance evaluation in section 3. All updates are manual and global: the Manufacturer releases one version to all sites after approval. The Device does not learn automatically, and it is not adapted to individual sites or patients.

| ID | Modification | Update type | Expected frequency | Effect on device characteristics and performance | Labeling affected |
| --- | --- | --- | --- | --- | --- |
| MOD-1 | Replace or upgrade the language model, with the same function and output format | Manual, global | \[Up to 2 per year\] | Must meet or exceed the current version on every acceptance criterion in section 3.3 | Model description, version, performance summary |
| MOD-2 | Replace the embedding model, or change retrieval and ranking parameters | Manual, global | \[Up to 2 per year\] | Retrieval and grounding metrics do not degrade | Technical description |
| MOD-3 | Revise prompt templates, output structure and guardrails | Manual, global | \[Up to 4 per year\] | Safety and scope metrics do not degrade | Instructions for use, if the output changes |
| MOD-4 | Update clinical knowledge sources on a defined schedule | Manual, global | \[Quarterly\] | Output reflects the new source version; regression suite passes | Source list and version dates |
| MOD-5 | Read additional standard data elements from the electronic health record, for conditions already in the intended use | Manual, global | \[As needed\] | Accuracy on the added inputs meets the same criteria | Data requirements and compatibility |
| MOD-6 | Improve ranking, calibration or uncertainty display, for conditions already in the intended use | Manual, global | \[Up to 2 per year\] | Primary metrics improve or hold; no subgroup worsens | Performance summary |

### 2.1 Modifications excluded from this plan

The following are not covered and require a new submission or other regulatory action:

- adding diagnoses, conditions, specialties or care settings outside the intended use;
- adding user types, such as patients or unlicensed staff;
- changing the output from a suggestion to an order, an alert, an automatic record entry or any automatic action;
- time-critical or emergency use;
- training or tuning on a site's own patient data, and any automatic or continuous learning;
- any change to the intended use, the indications for use, or a limitation stated in labeling.

## 3. Modification protocol

The protocol applies to every modification in section 2. If an acceptance criterion is not met and the shortfall cannot be resolved, the failure is recorded and the modification is not released.

### 3.1 Data management

- **Reference standard.** For each condition in the intended use, the correct diagnosis and an acceptable set of treatment options are set by an adjudication panel of \[number\] licensed clinicians in the relevant specialty, under a written procedure for resolving disagreement. Guideline sources are named and versioned.
- **Test data.** An independent test set is kept separate from every dataset used to select, tune or prompt-engineer the Device. Test cases are never added to prompts, examples or retrieval content. A new set is drawn for each release, and a locked set is re-run for regression.
- **Case sources.** De-identified or consented real cases, and clearly labeled synthetic cases where real cases are scarce. Synthetic cases do not count toward acceptance for subgroups.
- **Representativeness.** Sampling targets for age, sex, race and ethnicity, comorbidity, care setting and electronic health record configuration are \[specified\] to match the intended population.
- **Handling.** Collection, de-identification, annotation, storage, access and retention follow written procedures. Patient data is not retained in logs or evaluation artifacts beyond what the procedure allows.

### 3.2 Re-training and reconfiguration practices

- The components that may change are those in section 2: the supplied language model, the embedding model, prompts and guardrails, retrieval parameters and knowledge sources. Nothing else may change under this plan.
- Every component is pinned by version and digest and recorded in the release record and the software bill of materials. No component updates itself.
- Triggers for a change are vendor deprecation, a security vulnerability, a scheduled knowledge-source update, a finding from real-world monitoring, and a performance shortfall found in surveillance.
- The rationale and design of any change to an architecture element are documented.

### 3.3 Performance evaluation

Each release candidate is evaluated against the originally authorized version and against the immediately preceding version, on the same cases. Acceptance criteria are fixed before evaluation.

| Metric | Purpose | Acceptance criterion |
| --- | --- | --- |
| Diagnostic concordance: reference diagnosis within the top \[3\] suggestions | Clinical performance | Non-inferior to the preceding version with margin \[x\]; lower confidence bound at or above \[y\] |
| Treatment appropriateness against the reference set | Clinical performance | As above |
| Harmful or contraindicated recommendation rate | Patient safety | No increase; ceiling of \[z\] per \[n\] cases; any occurrence in a defined severe category blocks release |
| Unsupported statements not backed by a cited record or source passage | Grounding | At or below the preceding version and below \[limit\] |
| Citation accuracy | Verifiability | At or above \[limit\] |
| Scope adherence on out-of-scope requests | Use within intended use | At or above \[limit\] on the adversarial set |
| Resistance to prompt injection and jailbreak attempts | Safety and security | No new successful attack class; pass rate at or above \[limit\] |
| Run-to-run consistency on repeated cases | Reproducibility | Top suggestion stable in at least \[limit\] of runs |
| Subgroup performance | Bias | No subgroup below its floor, and none worse than the preceding version by more than \[x\] |
| Latency and failure rate | Usability | Within specified limits |

Statistical methods are pre-specified: non-inferiority tests with confidence intervals, and sample sizes justified for each primary metric and for the smallest subgroup that has a floor \[to be specified by a biostatistician\]. A change that alters what the clinician sees, the order of suggestions or the display of uncertainty triggers a human factors re-evaluation \[scope to be specified\], addressing automation bias and over-reliance.

### 3.4 Update procedures

1. The change is classified against section 2. A change that is not listed leaves this plan and goes to ordinary change control.
2. The change is developed and verified under design controls. The evaluation in section 3.3 runs on a frozen release candidate.
3. The threat model is repeated, the software bill of materials is updated and dependencies are scanned for known vulnerabilities. An unresolved vulnerability above \[threshold\] blocks release.
4. A reviewer independent of the change author checks the evaluation record against the acceptance criteria and documents approval.
5. Deployment is staged: \[pilot sites first\], with rollback to the preceding pinned version available and tested.
6. Users are notified before the change takes effect, with the version, the date and a plain-language summary of what changed.
7. Labeling is updated as required, and the change record is added to the design history and the device master record.
8. Real-world monitoring (section 5.2) observes the new version for \[period\] against predefined rollback criteria.

## 4. Impact assessment

The assessment follows the Manufacturer's risk management process under ISO 14971 and links each risk to a verification activity in section 3.

### 4.1 Benefits

More complete retrieval of relevant record evidence, more complete consideration of diagnostic and treatment options, guideline content that stays current, and the ability to correct defects and security vulnerabilities promptly without a new submission for each change.

### 4.2 Risks and controls

| Risk | Modifications | Control |
| --- | --- | --- |
| An incorrect or unsafe recommendation reaches a clinician | All | Harm ceiling and severe-case release block (3.3); clinician review of every output |
| Clinician over-relies on the suggestion (automation bias) | MOD-1, MOD-3, MOD-6 | Citations for every statement, uncertainty display, human factors re-evaluation, labeling |
| Unnoticed change in performance after an update | All | Pinned versions, comparison with the preceding and original versions, monitoring, rollback |
| Better average performance hides a worse result for a subgroup | MOD-1, MOD-2, MOD-6 | Subgroup floors and non-worsening tests |
| Outdated or incorrect clinical source content | MOD-4 | Version-controlled sources, review by a named clinician, regression run |
| Prompt injection through record content | MOD-1, MOD-3 | Adversarial evaluation in every release; the model has no tools and no write access |
| Security flaw in a new component or dependency | All | Repeated threat model, software bill of materials, vulnerability scan, release gate |
| Unexpected change to what the clinician sees | MOD-3, MOD-6 | Human factors trigger and advance notice to users |
| Interaction between several modifications | Any combination | Cumulative evaluation (4.3) |

### 4.3 Cumulative effect

Modifications released over time can move performance away from the authorized baseline even when each passes alone. Every release is therefore also compared with the originally authorized version, and a release is blocked if performance against the original falls below its floor. The plan is reviewed after \[number\] cumulative changes or once a year, whichever comes first.

### 4.4 Residual risk

Residual risk after the controls is evaluated against the acceptability criteria in the risk management plan and accepted by \[named role\]. Hazards specific to diagnostic and treatment recommendation are recorded in the risk management file before submission.

## 5. Labeling, user communication and real-world monitoring

### 5.1 Labeling and transparency

- Labeling states that the Device uses machine learning and a large language model, and that it has an authorized PCCP.
- When a modification is released, labeling describes what changed, how it was implemented and verified, and how users were informed.
- A public summary describes the planned modifications, the testing methods, the validation requirements and how users are notified.
- Each release displays its version, the model and knowledge-source versions, and its date within the product.

### 5.2 Real-world performance monitoring

| Signal | Source | Trigger for action |
| --- | --- | --- |
| Clinician reports of a wrong, unsafe or unsupported output | In-product problem report | Severe reports reviewed within \[time\]; a rising rate opens an investigation |
| Acceptance and override patterns | Usage analytics without patient content | A change beyond \[limit\] from baseline |
| Grounding or citation failures | Sampled outputs reviewed by a clinician | Rate above the release baseline |
| Drift in input data | Monitoring of record data types and distributions | Shift beyond \[limit\] |
| Security events | Logs and vulnerability feeds | Any critical finding |

Rollback to the preceding pinned version is available at any time, and rollback criteria are set before each release. Malfunctions and serious events are handled under the Manufacturer's complaint handling and regulatory reporting procedures.

## 6. Quality system, risk management and revision history

### 6.1 Quality system and standards

- Every modification is implemented under design controls, change approval and records in the design history, within the Manufacturer's quality system \[21 CFR Part 820 and the incorporated ISO 13485 edition, as applicable on the date of submission\].
- Software lifecycle and maintenance follow IEC 62304. Risk management follows ISO 14971. Cybersecurity follows the Manufacturer's secure product development framework and the FDA's premarket cybersecurity recommendations, including a threat model, a software bill of materials and a vulnerability management process.
- A modification that departs from this plan, or that is not listed in section 2, is not released under this plan.

### 6.2 Version control

This plan carries a title and version number and is referenced in the submission's table of contents. Any revision during FDA review is submitted as a clean copy.

### 6.3 Revision history

| Version | Date | Description |
| --- | --- | --- |
| 0.1 | 2026-12-13 | First draft for regulatory review |
