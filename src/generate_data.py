import pandas as pd
import numpy as np

import os
import yaml


def generate_data():
    with  open("params.yaml") as f:
        params = yaml.safe_load(f)["data"]


    np.random.seed(params["random_state"])

    n,feat=params["n_samples"],params["n_features"]

    X=np.random.rand(n,feat)
    y=(X[:,0]*2+X[:,1]-X[:,2]+np.random.rand(n)*0.5>1).astype(int)
    print(y,"checking Y ")

    cols=[f"feature_{i}" for i in range(feat)]
    df=pd.DataFrame(X,columns=cols) 
    df["target"]=y

    os.makedirs("data/raw", exist_ok=True)
    df.to_csv("data/raw/dataset.csv", index=False)
if __name__ == "__main__":
    generate_data()
