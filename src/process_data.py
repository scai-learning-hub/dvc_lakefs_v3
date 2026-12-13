import pandas as pd
import numpy as np

import os
import yaml

def process_data():
    with open ("params.yaml") as f:
        params = yaml.safe_load(f)["data"]

    df=pd.read_csv("data/raw/dataset.csv")
    
    split = int(len(df)*(1-params["test_size"]))

    train,test=df.iloc[:split],df.iloc[split:]

    os.makedirs("data/processed", exist_ok=True)
    train.to_csv("data/processed/train.csv", index=False)
    test.to_csv("data/processed/test.csv", index=False)

if __name__ == "__main__":
    process_data()