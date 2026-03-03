#!/usr/bin/env python3
"""
Generate 100+ tables in the SQLite database for testing large-scale graph support.
Creates a realistic data warehouse structure with fact and dimension tables.
"""

import sys
import os
from datetime import datetime

# Add parent directory to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.core.database import SessionLocal
from app.models.models import Dataset, Field, Relationship
from sqlalchemy import text

def clear_existing_data(db):
    """Clear existing datasets and relationships"""
    print("🗑️  Clearing existing data...")
    db.execute(text("DELETE FROM relationships"))
    db.execute(text("DELETE FROM fields"))
    db.execute(text("DELETE FROM datasets"))
    db.execute(text("DELETE FROM metrics"))
    db.commit()
    print("✅ Cleared existing data")

def generate_dimension_tables(db, count=30):
    """Generate dimension tables"""
    print(f"📊 Generating {count} dimension tables...")
    dimensions = []
    
    dim_types = [
        ("customers", ["customer_id", "name", "email", "country", "segment"]),
        ("products", ["product_id", "name", "category", "price", "sku"]),
        ("dates", ["date_id", "date", "year", "quarter", "month", "day"]),
        ("locations", ["location_id", "city", "state", "country", "region"]),
        ("employees", ["employee_id", "name", "department", "role", "hire_date"]),
        ("vendors", ["vendor_id", "name", "contact", "country", "rating"]),
        ("stores", ["store_id", "name", "location_id", "size", "type"]),
        ("channels", ["channel_id", "name", "type", "cost_per_click"]),
    ]
    
    for i in range(count):
        dim_type = dim_types[i % len(dim_types)]
        name = f"dim_{dim_type[0]}_{i // len(dim_types) + 1}" if i >= len(dim_types) else f"dim_{dim_type[0]}"
        
        dataset = Dataset(
            id=f"dim-{i}",
            name=name,
            type="table",
            description=f"Dimension table for {dim_type[0]}",
            owner="data-team",
            position_x=100.0 + (i % 10) * 200,
            position_y=100.0 + (i // 10) * 150,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow()
        )
        db.add(dataset)
        dimensions.append(dataset)
        
        # Add fields
        for idx, field_name in enumerate(dim_type[1]):
            field = Field(
                id=f"field-dim-{i}-{idx}",
                dataset_id=dataset.id,
                name=field_name,
                data_type="VARCHAR" if idx > 0 else "UUID",
                is_primary_key=(idx == 0),
                position=idx
            )
            db.add(field)
    
    db.commit()
    print(f"✅ Created {count} dimension tables")
    return dimensions

def generate_fact_tables(db, dimensions, count=50):
    """Generate fact tables with relationships to dimensions"""
    print(f"📈 Generating {count} fact tables...")
    facts = []
    
    fact_types = [
        ("sales", ["sale_id", "customer_id", "product_id", "date_id", "amount", "quantity"]),
        ("orders", ["order_id", "customer_id", "product_id", "date_id", "total", "status"]),
        ("inventory", ["inventory_id", "product_id", "store_id", "date_id", "quantity", "value"]),
        ("transactions", ["transaction_id", "customer_id", "date_id", "amount", "type"]),
        ("shipments", ["shipment_id", "order_id", "vendor_id", "date_id", "cost"]),
        ("clicks", ["click_id", "customer_id", "channel_id", "date_id", "timestamp"]),
    ]
    
    for i in range(count):
        fact_type = fact_types[i % len(fact_types)]
        name = f"fct_{fact_type[0]}_{i // len(fact_types) + 1}" if i >= len(fact_types) else f"fct_{fact_type[0]}"
        
        dataset = Dataset(
            id=f"fct-{i}",
            name=name,
            type="table",
            description=f"Fact table for {fact_type[0]}",
            owner="data-team",
            position_x=600.0 + (i % 10) * 200,
            position_y=100.0 + (i // 10) * 150,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow()
        )
        db.add(dataset)
        facts.append(dataset)
        
        # Add fields
        for idx, field_name in enumerate(fact_type[1]):
            field = Field(
                id=f"field-fct-{i}-{idx}",
                dataset_id=dataset.id,
                name=field_name,
                data_type="DECIMAL" if "amount" in field_name or "total" in field_name else "VARCHAR",
                is_primary_key=(idx == 0),
                position=idx
            )
            db.add(field)
    
    db.commit()
    print(f"✅ Created {count} fact tables")
    return facts

def generate_aggregate_tables(db, facts, count=30):
    """Generate aggregate/mart tables"""
    print(f"🎯 Generating {count} aggregate tables...")
    aggregates = []
    
    agg_types = [
        ("daily_sales", ["date", "total_sales", "order_count", "avg_order_value"]),
        ("customer_metrics", ["customer_id", "lifetime_value", "order_count", "last_order_date"]),
        ("product_performance", ["product_id", "total_revenue", "units_sold", "avg_price"]),
        ("monthly_summary", ["year_month", "revenue", "costs", "profit", "margin"]),
    ]
    
    for i in range(count):
        agg_type = agg_types[i % len(agg_types)]
        name = f"agg_{agg_type[0]}_{i // len(agg_types) + 1}" if i >= len(agg_types) else f"agg_{agg_type[0]}"
        
        dataset = Dataset(
            id=f"agg-{i}",
            name=name,
            type="table",
            description=f"Aggregate table for {agg_type[0]}",
            owner="analytics-team",
            position_x=1200.0 + (i % 10) * 200,
            position_y=100.0 + (i // 10) * 150,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow()
        )
        db.add(dataset)
        aggregates.append(dataset)
        
        # Add fields
        for idx, field_name in enumerate(agg_type[1]):
            field = Field(
                id=f"field-agg-{i}-{idx}",
                dataset_id=dataset.id,
                name=field_name,
                data_type="DECIMAL" if any(x in field_name for x in ["value", "revenue", "cost", "profit"]) else "VARCHAR",
                is_primary_key=(idx == 0),
                position=idx
            )
            db.add(field)
    
    db.commit()
    print(f"✅ Created {count} aggregate tables")
    return aggregates

def generate_relationships(db, dimensions, facts, aggregates):
    """Generate relationships between tables"""
    print("🔗 Generating relationships...")
    relationship_count = 0
    
    # Connect facts to dimensions (many-to-one)
    for i, fact in enumerate(facts[:30]):  # Limit to avoid too many relationships
        # Each fact connects to 2-4 random dimensions
        dim_count = min(3, len(dimensions))
        for j in range(dim_count):
            dim = dimensions[(i * 3 + j) % len(dimensions)]
            rel = Relationship(
                id=f"rel-fct-dim-{i}-{j}",
                source_id=dim.id,
                target_id=fact.id,
                relationship_type="one_to_many",
                created_at=datetime.utcnow()
            )
            db.add(rel)
            relationship_count += 1
    
    # Connect aggregates to facts (many-to-one)
    for i, agg in enumerate(aggregates[:20]):  # Limit relationships
        fact = facts[i % len(facts)]
        rel = Relationship(
            id=f"rel-agg-fct-{i}",
            source_id=fact.id,
            target_id=agg.id,
            relationship_type="one_to_many",
            created_at=datetime.utcnow()
        )
        db.add(rel)
        relationship_count += 1
    
    db.commit()
    print(f"✅ Created {relationship_count} relationships")

def main():
    print("=" * 60)
    print("🚀 Generating Large Dataset (100+ tables)")
    print("=" * 60)
    
    db = SessionLocal()
    
    try:
        # Clear existing data
        clear_existing_data(db)
        
        # Generate tables
        dimensions = generate_dimension_tables(db, count=30)
        facts = generate_fact_tables(db, dimensions, count=50)
        aggregates = generate_aggregate_tables(db, facts, count=30)
        
        # Generate relationships
        generate_relationships(db, dimensions, facts, aggregates)
        
        # Summary
        total_tables = len(dimensions) + len(facts) + len(aggregates)
        print("\n" + "=" * 60)
        print("✅ GENERATION COMPLETE")
        print("=" * 60)
        print(f"📊 Dimension Tables: {len(dimensions)}")
        print(f"📈 Fact Tables: {len(facts)}")
        print(f"🎯 Aggregate Tables: {len(aggregates)}")
        print(f"🔢 Total Tables: {total_tables}")
        print(f"🔗 Total Relationships: {db.query(Relationship).count()}")
        print("=" * 60)
        
    except Exception as e:
        print(f"❌ Error: {e}")
        db.rollback()
        raise
    finally:
        db.close()

if __name__ == "__main__":
    main()
