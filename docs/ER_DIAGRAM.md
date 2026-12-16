# ER diagram

Generated from `db/schema/02_tables.sql`. GitHub and VS Code (with a Mermaid extension) render it.

```mermaid
erDiagram
    users ||--|| wallets : has
    users ||--o{ items : sells
    categories ||--o{ items : classifies
    categories ||--o{ categories : "parent of"
    items ||--o| electronics_items : "is a"
    items ||--o| vehicle_items : "is a"
    items ||--o| collectible_items : "is a"
    items ||--|| auctions : "sold in"
    auctions ||--o{ bids : receives
    users ||--o{ bids : places
    auctions ||--o{ holds : reserves
    users ||--o{ holds : "has money held"
    auctions ||--o{ proxy_bids : has
    users ||--o{ proxy_bids : sets
    users |o--o{ auctions : "leads / wins"

    users {
        bigint id PK
        text name
        text email UK
        user_role role
    }
    wallets {
        bigint user_id PK, FK
        numeric balance
        numeric held_amount
        int version
    }
    categories {
        bigint id PK
        text name
        bigint parent_id FK
    }
    items {
        bigint id PK
        bigint seller_id FK
        bigint category_id FK
        item_type item_type
        text title
        item_details details "composite type"
    }
    electronics_items {
        bigint item_id PK, FK
        text brand
        text model
        int warranty_months
    }
    vehicle_items {
        bigint item_id PK, FK
        text make
        text model
        int year
        int mileage_km
        text vin UK
    }
    collectible_items {
        bigint item_id PK, FK
        text era
        text rarity
        bool certified
    }
    auctions {
        bigint id PK
        bigint item_id FK, UK
        numeric start_price
        numeric min_increment
        numeric current_high_bid
        bigint current_high_bidder FK
        timestamptz ends_at
        auction_status status
        interval snipe_window
        interval extend_by
        int extension_count
        bigint winner_id FK
        numeric final_price
        int version
    }
    holds {
        bigint user_id PK, FK
        bigint auction_id PK, FK
        numeric amount
    }
    proxy_bids {
        bigint auction_id PK, FK
        bigint bidder_id PK, FK
        numeric max_amount
        timestamptz placed_at
    }
    bids {
        bigint id PK
        bigint auction_id FK
        bigint bidder_id FK
        numeric amount
        bool is_auto
        timestamptz created_at
    }
    audit_log {
        bigint id PK
        bigint auction_id
        bigint user_id
        text action
        text outcome
        text reason
        text isolation_level
        timestamptz at
    }
```
