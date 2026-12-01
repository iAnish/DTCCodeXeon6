# Knowledge base for retrieval (RAG)

Every `.md` or `.txt` file in this folder is split on headings and indexed for retrieval.
Gemma 2 9B receives the best-matching passages with each diagnosis and must cite them by id
(`KB:<file>#<heading>`).

These starter notes are generic workshop guidance written for the demo. For production, add:

- OEM service-manual sections (diagnostic flow charts, specifications)
- Technical service bulletins (TSBs) for your makes and models
- Your own repair history: one note per resolved fault (complaint, cause, correction)

After adding files, call `POST /api/v1/knowledge/reload` or restart the API container.
