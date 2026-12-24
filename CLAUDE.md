# Build principles (mandatory for every change)
- SRP: each module, service, component and function has one responsibility.
- SOLID: depend on abstractions; extend rather than modify; no god classes/components.
- DRY: reuse existing services, helpers, components and patterns; never duplicate logic or business rules.
- Jakob's law: use familiar, standard UI patterns; no novel interactions.
- Backend is the single source of truth; the frontend only renders (no business calculations in the frontend).
- No git commands; the developer handles all git work.
- Keep token use low: grep before reading, read only relevant sections, run only relevant tests.
