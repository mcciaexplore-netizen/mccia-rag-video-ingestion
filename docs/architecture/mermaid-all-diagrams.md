# MCCIA Video RAG: Agentic Graph RAG architecture (Mermaid)

Paste any block into a Mermaid importer (draw.io: Arrange > Insert > Advanced > Mermaid; Excalidraw: Mermaid to Excalidraw; or your whiteboard's Mermaid app), or view this file on GitHub.

## Overview: three planes

```mermaid
flowchart TB
  subgraph ING["Ingestion plane (runs in the background)"]
    direction LR
    upload["<b>Upload or Drive</b><br/>registered in place,<br/>big files never copied"] --> queue["<b>Job queue</b><br/>one job per video,<br/>atomic claim, lease, heartbeat"]
    queue --> workers["<b>Worker pool</b><br/>N = threads x processes x machines,<br/>slots cap heavy steps"]
    workers --> stages["<b>Stages per video</b><br/>audio, transcribe, speakers, names,<br/>index, summary, graph"]
  end
  subgraph KNOW["Knowledge plane (shared by every worker and server)"]
    direction LR
    files["<b>Media and files</b><br/>originals, WAV, transcripts, clips"]
    registry["<b>Registry, slots</b><br/>videos, jobs, slot leases;<br/>SQLite, then Postgres"]
    indexes["<b>Search indexes</b><br/>passages and summaries,<br/>one multilingual model"]
    kgraph[("<b>Knowledge graph</b><br/>entities, mentions, relations,<br/>linked across videos")]
  end
  subgraph QUERY["Query plane (runs for each question)"]
    direction LR
    router["<b>Router</b><br/>one video, library,<br/>compare, which, connect"]
    fast["<b>Fast path</b><br/>one video: today's routes, 1-2 LLM calls"]
    agent["<b>Graph agent</b><br/>library and compare:<br/>graph and search tools"]
    answer["<b>Answer</b><br/>grouped by video, speaker per point,<br/>playable sources"]
    router --> fast --> answer
    router --> agent --> answer
  end
  stages -- "each stage writes its result" --> KNOW
  KNOW -- "the fast path and the agent read these" --> QUERY
  classDef accent fill:#E6EEFB,stroke:#2F6FDB,stroke-width:2px,color:#2C2C2A;
classDef box fill:#FFFFFF,stroke:#8C8A82,color:#2C2C2A;
  class kgraph,agent accent;
  class upload,queue,workers,stages,files,registry,indexes,router,fast,answer box;
```

## Full architecture: video file to answer

```mermaid
flowchart TB
  subgraph L1["1 Video in"]
    direction LR
    vin["<b>Video in</b><br/>upload, Drive import,<br/>or a folder on disk"] --> batch["<b>Batch</b><br/>N files, P at once,<br/>shared options"]
    batch --> register["<b>Register</b><br/>in place, no copy;<br/>fast fingerprint"] --> q["<b>Queue + workers</b><br/>N workers claim jobs;<br/>slots cap heavy steps"]
  end
  subgraph L2["2 Media to text"]
    direction LR
    audio["<b>Audio</b><br/>ffmpeg, 16 kHz WAV,<br/>0.12 GB per hour"] --> pieces["<b>Pieces + language</b><br/>pieces up to 20 s,<br/>language per piece"]
    pieces --> english["<b>English</b><br/>Groq Whisper,<br/>10-minute batches"]
    pieces --> indic["<b>Hindi, Marathi</b><br/>IndicConformer,<br/>local, on the CPU"]
    audio --> speakers["<b>Speakers</b><br/>sherpa-onnx, own process,<br/>in parallel"]
    english --> transcript["<b>Transcript</b><br/>segments with start, end, words<br/>and the language of each piece"]
    indic --> transcript
  end
  subgraph L3["3 Understanding"]
    direction LR
    who["<b>Who is who</b><br/>names checked in text,<br/>host or guest"] --> passages["<b>Passages</b><br/>per speaker turn,<br/>with time and name"]
    passages --> embed["<b>Embeddings</b><br/>one multilingual model,<br/>all videos"] --> summaries["<b>Summaries</b><br/>section summaries<br/>and one overview"]
    passages --> extract["<b>Graph extraction</b><br/>entities, relations, quotes, checked<br/>against the text, merged across videos"]
  end
  subgraph L4["4 Knowledge stores"]
    direction LR
    kg[("<b>Knowledge graph</b><br/>entities, mentions, relations")]
    reg["<b>Registry, queue</b><br/>videos, jobs, slots;<br/>SQLite, then Postgres"]
    idx["<b>Search indexes</b><br/>passages and summaries"]
    files["<b>Media, work files</b><br/>originals, WAV, transcripts, clips"]
  end
  subgraph L5["5 Ask"]
    direction LR
    question["<b>Question</b><br/>with chat memory;<br/>follow-ups rewritten"] --> router["<b>Router</b><br/>one video, library,<br/>compare, connect"]
    router --> agent["<b>Graph agent</b><br/>graph and search tools,<br/>5 rounds max"] --> answer["<b>Answer</b><br/>grouped by video, speaker per point,<br/>timestamp chips"]
    router --> fast["<b>Fast path</b><br/>time, list, overview,<br/>hybrid search"] --> answer
  end
  subgraph L6["6 Watch the moment"]
    direction LR
    copy["<b>Browser copy</b><br/>from the original,<br/>H.264, noise removed"] --> clips["<b>Section clips</b><br/>cut in advance<br/>after processing"] --> player["<b>Section player</b><br/>jumps to the second,<br/>sound boost"]
    chip["<b>Timestamp chip</b><br/>on each answer part,<br/>opens the player"] --> player
  end
  q -- "a worker runs each video" --> audio
  speakers -- "transcript and speakers" --> who
  transcript --> who
  extract --> kg
  embed --> idx
  summaries --> files
  idx -- "both paths read the stores" --> L5
  answer --> chip
  classDef accent fill:#E6EEFB,stroke:#2F6FDB,stroke-width:2px,color:#2C2C2A;
classDef box fill:#FFFFFF,stroke:#8C8A82,color:#2C2C2A;
  class extract,kg,agent accent;
  class vin,batch,register,q,audio,pieces,english,indic,speakers,transcript,who,passages,embed,summaries,reg,idx,files,question,router,fast,answer,copy,clips,player,chip box;
```

## Agent loop

```mermaid
flowchart LR
  question["<b>Question</b><br/>with All videos"] --> router["<b>Router</b><br/>library or compare"]
  router --> agent["<b>Agent (Gemini)</b><br/>plans the next step,<br/>calls a tool or answers;<br/>at most 8 tool calls, 5 rounds"]
  subgraph TOOLS["Read-only tools"]
    graphtools["<b>Graph tools</b><br/>find_entities<br/>entity_profile<br/>related<br/>connect"]
    searchtools["<b>Search and read tools</b><br/>search_library<br/>get_transcript<br/>get_summary<br/>list_videos"]
  end
  agent -- "call" --> TOOLS
  TOOLS -- "result" --> agent
  agent -- "answer written" --> answer["<b>Answer</b><br/>grouped by video, with<br/>speakers and time ranges"]
  agent -- "on failure" --> fallback["<b>Fallback</b><br/>two-stage search,<br/>one answer call"] --> answer
  classDef accent fill:#E6EEFB,stroke:#2F6FDB,stroke-width:2px,color:#2C2C2A;
classDef box fill:#FFFFFF,stroke:#8C8A82,color:#2C2C2A;
  class agent accent;
  class question,router,graphtools,searchtools,answer,fallback box;
```

## Batch of N files and global slots

```mermaid
flowchart LR
  batch["<b>Batch</b><br/>N files chosen<br/>P at once<br/>shared options"] --> scheduler["<b>Scheduler</b><br/>next file whose batch<br/>runs fewer than P; in turn"]
  scheduler --> fa["<b>File A</b><br/>speaker detection<br/>(holds diarize slot)"]
  scheduler --> fb["<b>File B</b><br/>transcribing<br/>Groq pieces"]
  scheduler --> fc["<b>File C</b><br/>summary and graph<br/>LLM batches"]
  fa --> slots["<b>Global slots</b><br/>groq_asr: 3<br/>llm: 4<br/>diarize: 1<br/>indic_asr: 1<br/>proxy: 1<br/>graph_merge: 1"]
  fb --> slots
  fc --> slots
  note["A bigger N or P only lengthens the queue:<br/>the slots keep the total load fixed."] -.- slots
  classDef accent fill:#E6EEFB,stroke:#2F6FDB,stroke-width:2px,color:#2C2C2A;
classDef box fill:#FFFFFF,stroke:#8C8A82,color:#2C2C2A;
  class slots accent;
  class batch,scheduler,fa,fb,fc box;
```

## Scaling from 2 to N workers

```mermaid
flowchart LR
  subgraph A["This laptop"]
    direction TB
    a1["<b>Workers</b><br/>2 threads in the server"] ~~~ a2["<b>Queue and slots</b><br/>SQLite jobs.db"] ~~~ a3["<b>Media, work files</b><br/>local D: drive"] ~~~ a4["<b>Indexes, graph</b><br/>FAISS + SQLite"] ~~~ a5["<b>API</b><br/>one Flask process"]
  end
  subgraph B["One larger server"]
    direction TB
    b1["<b>Workers</b><br/>JOB_WORKERS x processes"] ~~~ b2["<b>Queue and slots</b><br/>SQLite still enough"] ~~~ b3["<b>Media, work files</b><br/>local disk"] ~~~ b4["<b>Indexes, graph</b><br/>FAISS or local Postgres"] ~~~ b5["<b>API</b><br/>several API processes"]
  end
  subgraph C["Several machines"]
    direction TB
    c1["<b>Workers</b><br/>any number per machine"] ~~~ c2["<b>Queue and slots</b><br/>Postgres, SKIP LOCKED"] ~~~ c3["<b>Media, work files</b><br/>shared object storage"] ~~~ c4["<b>Indexes, graph</b><br/>Postgres + pgvector"] ~~~ c5["<b>API</b><br/>replicas + load balancer"]
  end
  A --> B --> C
  classDef accent fill:#E6EEFB,stroke:#2F6FDB,stroke-width:2px,color:#2C2C2A;
classDef box fill:#FFFFFF,stroke:#8C8A82,color:#2C2C2A;
  class c2 accent;
  class a1,a2,a3,a4,a5,b1,b2,b3,b4,b5,c1,c3,c4,c5 box;
```

## Data model

```mermaid
erDiagram
  VIDEOS ||--o{ JOBS : "processed by"
  BATCHES ||--o{ JOBS : groups
  VIDEOS ||--o{ PASSAGES : has
  VIDEOS ||--o{ SUMMARIES : has
  VIDEOS ||--o{ MENTIONS : "said in"
  ENTITIES ||--o{ MENTIONS : "mentioned as"
  ENTITIES ||--o{ RELATIONS : "source of"
  ENTITIES ||--o{ RELATIONS : "target of"
  VIDEOS ||--o{ RELATIONS : "evidence in"
  VIDEOS ||--|| GRAPH_BUILDS : "graph state"
  VIDEOS {
    string video_id PK
    string owner
    string file_path
    string fingerprint
    string status
    float duration_sec
    string language
  }
  JOBS {
    string job_id PK
    string video_id FK
    string batch_id FK
    string status
    string stage
    int attempts
    string worker_id
    float lease_until
  }
  BATCHES {
    string batch_id PK
    string owner
    int parallel
    json options
    string status
    json file_counts
  }
  SLOTS {
    string name
    string holder
    string host
    int pid
    float heartbeat
  }
  PASSAGES {
    string video_id FK
    float start_sec PK
    float end_sec
    text text
    string speaker_name
    int turn_id
    vector embedding
  }
  SUMMARIES {
    string video_id FK
    string level
    float start_sec
    float end_sec
    text text
    vector embedding
  }
  ENTITIES {
    string entity_id PK
    string type
    string name
    string canonical_key
    json aliases
    text description
  }
  MENTIONS {
    string entity_id FK
    string video_id FK
    float start_sec
    float end_sec
    string speaker
    text quote
  }
  RELATIONS {
    string src_entity FK
    string dst_entity FK
    string type
    string video_id FK
    float start_sec
    string speaker
    text evidence
  }
  GRAPH_BUILDS {
    string video_id PK
    string index_fp
    string status
    int batches_done
    float built_at
  }
```
