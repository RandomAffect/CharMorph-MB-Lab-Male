This Blender 5.2 LTS development release provides a versioned MB-Lab Male download for CharMorph with the shared rigging resources and eye textures included in the model package.

## Install MB-Lab Male

- **Online.** With the CharMorph add-on installed, open its preferences, choose **Online**, and select **Download** beside MB-Lab Male.
- **From disk.** Download `mb_male-blender-5.2.lts-dev.0.zip` under **Assets**. In CharMorph’s preferences, choose **Local Folder**, select the folder containing the ZIP, and select **Install** beside MB-Lab Male.

## Model changes since v1.0

- The model configuration loads the shared material library, metarig, bone definitions, and Rigify tweaks from the installed model folder.
- The iris and sclera textures are included in the model’s `textures/` folder. The texture settings explicitly mark the iris bump, sclera mask, and translucency mask as Non-Color data.

## Release packaging

The ZIP packages the tagged model under `mb_male/` and records its source Git tree in the ZIP comment. The builder checks required model files, member paths, and archive integrity. For files tracked with Git LFS, it verifies the payload size and SHA-256 against the source pointer.

The workflow names the ZIP after the tag and marks newly published numbered development releases as latest so CharMorph can discover them online. It verifies the uploaded asset’s size and SHA-256 before publishing a draft and checks both again on reruns.
