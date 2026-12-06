import os, shutil, random, json
import tensorflow as tf

SRC = "garbage_classification"      # unzipped Kaggle folder (contains the 12 class folders)
DATASET = "data"
MAPPING = {
    "biological": "organic",
    "cardboard": "recyclable", "paper": "recyclable", "plastic": "recyclable",
    "metal": "recyclable", "brown-glass": "recyclable", "green-glass": "recyclable",
    "white-glass": "recyclable",
    "trash": "general", "clothes": "general", "shoes": "general", "battery": "general",
}
MAX_PER_SRC_CLASS = 600             # keeps classes roughly balanced
IMG = 224
BATCH = 32

def prepare():
    if os.path.exists(DATASET) and os.listdir(DATASET):
        print("data/ already exists, skipping copy (your own photos are safe there)")
        return
    for src_cls, DATASET_cls in MAPPING.items():
        os.makedirs(f"{DATASET}/{DATASET_cls}", exist_ok=True)
        files = os.listdir(f"{SRC}/{src_cls}")
        random.shuffle(files)
        for f in files[:MAX_PER_SRC_CLASS]:
            shutil.copy(f"{SRC}/{src_cls}/{f}", f"{DATASET}/{DATASET_cls}/{src_cls}_{f}")

def train():
    train_ds = tf.keras.utils.image_dataset_from_directory(
        DATASET, validation_split=0.2, subset="training", seed=42,
        image_size=(IMG, IMG), batch_size=BATCH)
    val_ds = tf.keras.utils.image_dataset_from_directory(
        DATASET, validation_split=0.2, subset="validation", seed=42,
        image_size=(IMG, IMG), batch_size=BATCH)
    class_names = train_ds.class_names
    print("Classes:", class_names)
    with open("labels.json", "w") as f:
        json.dump(class_names, f)

    aug = tf.keras.Sequential([
        tf.keras.layers.RandomFlip("horizontal"),
        tf.keras.layers.RandomRotation(0.1),
        tf.keras.layers.RandomZoom(0.1),
        tf.keras.layers.RandomBrightness(0.2),
    ])
    base = tf.keras.applications.MobileNetV2(
        input_shape=(IMG, IMG, 3), include_top=False, weights="imagenet")
    base.trainable = False

    inputs = tf.keras.Input((IMG, IMG, 3))
    x = aug(inputs)
    x = tf.keras.applications.mobilenet_v2.preprocess_input(x)
    x = base(x, training=False)
    x = tf.keras.layers.GlobalAveragePooling2D()(x)
    x = tf.keras.layers.Dropout(0.3)(x)
    outputs = tf.keras.layers.Dense(len(class_names), activation="softmax")(x)
    model = tf.keras.Model(inputs, outputs)

    model.compile(optimizer=tf.keras.optimizers.Adam(1e-3),
                  loss="sparse_categorical_crossentropy", metrics=["accuracy"])
    model.fit(train_ds, validation_data=val_ds, epochs=8)

    # fine-tune top layers
    base.trainable = True
    for layer in base.layers[:-30]:
        layer.trainable = False
    model.compile(optimizer=tf.keras.optimizers.Adam(1e-5),
                  loss="sparse_categorical_crossentropy", metrics=["accuracy"])
    model.fit(train_ds, validation_data=val_ds, epochs=5)

    model.save("waste_model.keras")
    print("Saved waste_model.keras and labels.json")

if __name__ == "__main__":
    prepare()
    train()