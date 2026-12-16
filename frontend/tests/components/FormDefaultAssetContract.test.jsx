/* global jest, describe, it, beforeEach, expect */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils/test-utils';
import FormDefaultAsset from '../../src/assets/components/FormDefaultAsset';

jest.unmock('react-hook-form');

const mockCreate = jest.fn();
let mockApiErrors = {};
let mockSubmitErrorMessage = '';

jest.mock('../../src/assets/hooks/useDefaultAssetMutations', () => ({
  __esModule: true,
  default: () => ({
    mutateCreateDefaultAsset: mockCreate,
    mutateUpdateDefaultAsset: jest.fn(),
    errorDefaultAsset: mockApiErrors,
    submitErrorMessage: mockSubmitErrorMessage,
    setError: jest.fn(),
    clearFieldError: jest.fn(),
  }),
}));

const props = () => ({
  open: true,
  onClose: jest.fn(),
  setInstrumentoSelecionado: jest.fn(),
  adminPreview: false,
  asset: null,
});

async function selectRequiredChoices(user) {
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /tipo de serviço/i }));
  await user.click(screen.getByRole('option', { name: 'Acreditado' }));
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /tipo de sinal/i }));
  await user.click(screen.getByRole('option', { name: 'Digital' }));
}

describe('FormDefaultAsset API contract', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockApiErrors = {};
    mockSubmitErrorMessage = '';
  });

  it('keeps the required backend fields in the form instead of sending an incomplete request', async () => {
    const user = userEvent.setup();
    render(<FormDefaultAsset {...props()} />);

    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    expect(mockCreate).not.toHaveBeenCalled();
    expect(screen.getByText('Informe a descrição.')).toBeInTheDocument();
    expect(screen.getByText('Selecione o tipo de serviço.')).toBeInTheDocument();
    expect(screen.getByText('Selecione o tipo de sinal.')).toBeInTheDocument();
  });

  it('keeps a visible API error and entered data when base creation fails', async () => {
    const user = userEvent.setup();
    const view = render(<FormDefaultAsset {...props()} />);
    const description = screen.getByRole('textbox', { name: /descrição/i });
    await user.type(description, 'Instrumento do cliente');

    mockApiErrors = { tipo_de_servico: ['Selecione uma opção válida.'] };
    mockSubmitErrorMessage = 'Não foi possível criar o instrumento base. Revise os campos indicados.';
    view.rerender(<FormDefaultAsset {...props()} />);

    expect(screen.getByText(mockSubmitErrorMessage)).toBeInTheDocument();
    expect(screen.getByText('Selecione uma opção válida.')).toBeInTheDocument();
    expect(description).toHaveValue('Instrumento do cliente');
  });

  it('sends a decimal comma in an administrator price as a backend-compatible decimal', async () => {
    const user = userEvent.setup();
    render(<FormDefaultAsset {...props()} adminPreview clientId={61} />);

    await user.type(screen.getByRole('textbox', { name: /descrição/i }), 'Termômetro');
    await selectRequiredChoices(user);
    await user.type(screen.getByRole('textbox', { name: /no cliente/i }), '10,50');
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    await waitFor(() => expect(mockCreate).toHaveBeenCalledWith(expect.objectContaining({
      cliente: 61,
      descricao: 'Termômetro',
      tipoDeServico: 'A',
      tipoSinal: 'D',
      precoCalibracaoNoCliente: '10.50',
    })));
  });

  it('does not send more than two decimal places for a measurement limit', async () => {
    const user = userEvent.setup();
    render(<FormDefaultAsset {...props()} />);

    await user.type(screen.getByRole('textbox', { name: /descrição/i }), 'Termômetro');
    await selectRequiredChoices(user);
    fireEvent.change(screen.getByRole('textbox', { name: /valor mínimo/i }), {
      target: { value: '1.234' },
    });
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    expect(mockCreate).not.toHaveBeenCalled();
    expect(screen.getByText('Use no máximo duas casas decimais.')).toBeInTheDocument();
  });
});
