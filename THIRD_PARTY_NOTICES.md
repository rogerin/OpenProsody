# Third-party notices

This repository integrates third-party software and model artifacts but does not redistribute their weights.

## OmniVoice

- Project: <https://github.com/k2-fsa/OmniVoice>
- Integration target: `omnivoice==0.2.0`
- Upstream source-code license: Apache License 2.0
- Model: <https://huggingface.co/k2-fsa/OmniVoice>

The upstream model card distinguishes the code license from the pre-trained model terms and currently describes the pre-trained model as CC-BY-NC. Verify the current model card before deployment or commercial use.

## Higgs Audio V2 tokenizer

The OmniVoice checkpoint includes an audio tokenizer distributed under the Boson Higgs Audio 2 Community License:

<https://huggingface.co/k2-fsa/OmniVoice/blob/main/audio_tokenizer/LICENSE>

That license includes attribution requirements and an additional-license condition tied to the annual active-user threshold stated in its text. Review it independently before offering a public or commercial service.

## DeepSeek API

- Documentation: <https://api-docs.deepseek.com/>
- Model used by default: `deepseek-v4-flash`

API use is governed by DeepSeek's current platform terms, privacy terms, and pricing. This application sends only the selected state and the text submitted for regional adaptation; it does not send uploaded or generated audio to DeepSeek.
